"""Pure-Python Waveform Word Aligner for EncoMie One-Word Caption.

Aligns sentence-level SRT entries to word-level timestamps using bundled FFmpeg
(4 kHz speech-bandpass PCM envelope) with zero extra third-party dependencies:
  1. Auto pass-through if input SRT is already word-level (avg <= 1.35 words/entry).
  2. Speech-bandpass (200-3800 Hz) 10ms RMS envelope + thread-safe LRU cache.
  3. Adaptive VAD + breath-noise peak gate (rejects quiet breath intakes).
  4. Punctuation-aware monotonic Island DP + energy-valley boundary snapping.
  5. Flicker-free gap bridging (< 80 ms) and optional 1-3 word grouping.
"""

from __future__ import annotations

import array
from collections import OrderedDict
from dataclasses import dataclass
import logging
import math
import os
import re
import subprocess
import sys
import threading
from typing import Callable, Optional

from core.app_paths import get_ffmpeg_path
from core.subtitle_model import SubtitleEntry, ms_to_srt

_log = logging.getLogger("encomie.word_aligner")

_VOWEL_GROUP_RE = re.compile(
    r"[aeiouyAEIOUYàáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹý]+"
)
_MAJOR_PUNCT_RE = re.compile(r"[.!?…]+$")
_MINOR_PUNCT_RE = re.compile(r"[,;:—–]+$")
_SOFT_TRAILING_PUNCT_RE = re.compile(r"[,.;:]+$")
_TAG_RE = re.compile(r"<[^>]+>|\{\\[^}]+\}")

_ENVELOPE_CACHE_MAX = 4
_ENVELOPE_CACHE: OrderedDict[tuple, tuple[list[float], list[float]]] = OrderedDict()
_ENVELOPE_CACHE_LOCK = threading.Lock()


def _subprocess_flags() -> int:
    if sys.platform.startswith("win"):
        return getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return 0


def tokenize_entry(text: str) -> list[str]:
    """Split a subtitle cue's text into clean word tokens."""
    cleaned = _TAG_RE.sub("", text or "")
    return [tok for tok in cleaned.split() if tok]


def format_caption_text(text: str, *, uppercase: bool = True, strip_punct: bool = True) -> str:
    """Format a word or short phrase for One-Word Caption display."""
    out = _TAG_RE.sub("", text or "").strip()
    if strip_punct:
        tokens = out.split()
        tokens = [_SOFT_TRAILING_PUNCT_RE.sub("", t) for t in tokens]
        out = " ".join(t for t in tokens if t)
    if uppercase:
        out = out.upper()
    return out


def is_already_word_level(entries: list[SubtitleEntry]) -> bool:
    """Return True if SRT entries are already word-level (e.g. from Whisper/CapCut)."""
    counts = [len(tokenize_entry(e.text)) for e in entries]
    non_empty = [c for c in counts if c > 0]
    if not non_empty:
        return False
    return (sum(non_empty) / float(len(non_empty))) <= 1.35


def estimate_word_weight(word: str) -> float:
    """Estimate relative spoken duration weight from syllables, digits, and length."""
    core = re.sub(r"^[^\w$€£¥%]+|[^\w%]+$", "", word)
    if not core:
        return 1.0
    digits = re.findall(r"\d+", core)
    if digits:
        syl = max(1.5, sum(max(1.0, len(d) * 0.9) for d in digits))
        if "$" in word or "%" in word:
            syl += 1.5
    else:
        syl = float(len(_VOWEL_GROUP_RE.findall(core)))
        if len(core) > 2 and core.lower().endswith("e") and not core.lower().endswith(("le", "ee", "ye")):
            syl = max(1.0, syl - 0.7)
        syl = max(1.0, syl) + len(core) * 0.12
    return max(0.8, syl)


def _punct_pause_weight(word: str) -> float:
    if _MAJOR_PUNCT_RE.search(word):
        return 1.6
    if _MINOR_PUNCT_RE.search(word):
        return 1.0
    return 0.0


def _percentile(vals: list[float], p: float) -> float:
    if not vals:
        return -80.0
    s = sorted(vals)
    idx = max(0, min(len(s) - 1, int(round((p / 100.0) * (len(s) - 1)))))
    return s[idx]


def extract_speech_envelope(
    audio_path: str,
    *,
    max_duration_s: Optional[float] = None,
    frame_ms: int = 10,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> tuple[list[float], list[float]]:
    """Decode audio via bundled FFmpeg (200-3800 Hz speech bandpass, 4 kHz mono)
    and return (linear_rms, db_rms) at `frame_ms` resolution.
    """
    if not audio_path or not os.path.exists(audio_path):
        return [], []

    st = os.stat(audio_path)
    cache_key = (os.path.abspath(audio_path), st.st_mtime_ns, st.st_size, max_duration_s, frame_ms)
    with _ENVELOPE_CACHE_LOCK:
        cached = _ENVELOPE_CACHE.get(cache_key)
        if cached is not None:
            _ENVELOPE_CACHE.move_to_end(cache_key)
            return cached

    if cancel_check and cancel_check():
        return [], []

    sr = 4000
    hop = max(1, sr * frame_ms // 1000)  # 40 samples @ 4 kHz for 10ms
    cmd = [get_ffmpeg_path(), "-v", "error"]
    if max_duration_s is not None and max_duration_s > 0:
        cmd.extend(["-t", f"{float(max_duration_s):.3f}"])
    cmd.extend([
        "-i", audio_path,
        "-vn",
        "-af", "highpass=f=200,lowpass=f=3800",
        "-ac", "1",
        "-ar", str(sr),
        "-f", "s16le",
        "-",
    ])
    timeout_s = 30 if (max_duration_s is not None and max_duration_s <= 65) else 60
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            creationflags=_subprocess_flags(),
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired:
        _log.warning(
            "FFmpeg speech envelope extraction timed out after %ss for %s",
            timeout_s,
            audio_path,
        )
        return [], []
    if proc.returncode != 0 or not proc.stdout:
        return [], []

    if cancel_check and cancel_check():
        return [], []

    samples = array.array("h")
    # Ensure even byte length for 16-bit PCM
    raw = proc.stdout
    if len(raw) % 2:
        raw = raw[:-1]
    samples.frombytes(raw)
    n_frames = len(samples) // hop
    if n_frames <= 0:
        return [], []

    rms: list[float] = []
    db: list[float] = []
    inv_norm = 1.0 / 32768.0
    for i in range(n_frames):
        chunk = samples[i * hop : (i + 1) * hop]
        r = math.sqrt(sum(x * x for x in chunk) / hop) * inv_norm
        rms.append(r)
        db.append(20.0 * math.log10(r + 1e-9))

    with _ENVELOPE_CACHE_LOCK:
        _ENVELOPE_CACHE[cache_key] = (rms, db)
        _ENVELOPE_CACHE.move_to_end(cache_key)
        while len(_ENVELOPE_CACHE) > _ENVELOPE_CACHE_MAX:
            _ENVELOPE_CACHE.popitem(last=False)

    return rms, db


def extract_preview_audio_wav(audio_path: str, out_wav_path: str, duration_s: float = 60.0) -> bool:
    """Extract the first `duration_s` seconds of any audio/video file to PCM WAV for QMediaPlayer."""
    if not audio_path or not os.path.exists(audio_path):
        return False
    cmd = [
        get_ffmpeg_path(), "-y", "-v", "error",
        "-t", f"{float(duration_s):.3f}",
        "-i", audio_path,
        "-vn", "-ac", "2", "-ar", "44100",
        "-c:a", "pcm_s16le",
        out_wav_path,
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            creationflags=_subprocess_flags(),
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        _log.warning(
            "FFmpeg preview WAV extraction timed out after 30s for %s",
            audio_path,
        )
        return False
    return proc.returncode == 0 and os.path.exists(out_wav_path) and os.path.getsize(out_wav_path) > 44


def _find_speech_islands(
    db_seg: list[float],
    thresh_db: float,
    min_peak_db: float,
    min_pause: int = 10,
    min_island: int = 4,
) -> list[tuple[int, int]]:
    """Find contiguous speech islands, bridging tiny dips and rejecting quiet breath noise."""
    n = len(db_seg)
    if n == 0:
        return []
    active = [v > thresh_db for v in db_seg]
    in_gap = False
    gap_start = 0
    for i in range(n):
        if not active[i]:
            if not in_gap:
                in_gap = True
                gap_start = i
        else:
            if in_gap:
                if i - gap_start < min_pause and gap_start > 0:
                    for k in range(gap_start, i):
                        active[k] = True
                in_gap = False

    islands: list[tuple[int, int]] = []
    i = 0
    while i < n:
        if active[i]:
            j = i + 1
            while j < n and active[j]:
                j += 1
            if j - i >= min_island and max(db_seg[i:j]) >= min_peak_db:
                islands.append((i, j))
            i = j
        else:
            i += 1
    return islands


def _partition_words_dp(
    words: list[str],
    weights: list[float],
    islands: list[tuple[int, int]],
) -> list[list[int]]:
    """Monotonically assign words to speech islands matching duration proportions + punctuation."""
    W = len(words)
    K = len(islands)
    if K == 1 or W <= 1:
        return [list(range(W))] + [[] for _ in range(K - 1)]

    isl_durs = [max(1, b - a) for a, b in islands]
    tot_isl = float(sum(isl_durs))
    isl_props = [d / tot_isl for d in isl_durs]

    tot_w = float(sum(weights)) or 1.0
    pref = [0.0]
    for wt in weights:
        pref.append(pref[-1] + wt / tot_w)

    inf = 1e9
    dp = [[inf] * (W + 1) for _ in range(K + 1)]
    back = [[0] * (W + 1) for _ in range(K + 1)]
    dp[0][0] = 0.0

    for k in range(1, K + 1):
        for w in range(k, W - (K - k) + 1):
            for prev_w in range(k - 1, w):
                diff = abs((pref[w] - pref[prev_w]) - isl_props[k - 1])
                bonus = -0.06 * _punct_pause_weight(words[w - 1]) if (k < K and w > 0) else 0.0
                cost = dp[k - 1][prev_w] + diff * diff + bonus
                if cost < dp[k][w]:
                    dp[k][w] = cost
                    back[k][w] = prev_w

    groups: list[list[int]] = [[] for _ in range(K)]
    cur_w = W
    for k in range(K, 0, -1):
        prev_w = back[k][cur_w]
        groups[k - 1] = list(range(prev_w, cur_w))
        cur_w = prev_w
    return groups


def _split_syllable_fallback(words: list[str], start_ms: int, end_ms: int) -> list[tuple[str, int, int]]:
    dur = max(1, end_ms - start_ms)
    weights = [
        estimate_word_weight(w) + (0.4 * _punct_pause_weight(w) if i < len(words) - 1 else 0.0)
        for i, w in enumerate(words)
    ]
    total = sum(weights) or 1.0
    out: list[tuple[str, int, int]] = []
    cur = float(start_ms)
    for i, (w, wt) in enumerate(zip(words, weights)):
        nxt = float(end_ms) if i == len(words) - 1 else cur + dur * (wt / total)
        ws = int(round(cur))
        we = max(ws + 1, int(round(nxt)))
        out.append((w, ws, we))
        cur = nxt
    return out


def _group_word_spans(
    spans: list[tuple[str, int, int]],
    max_words: int,
    max_bridge_pause_ms: int = 120,
) -> list[tuple[str, int, int]]:
    """Group consecutive words into chunks of up to `max_words` without bridging long pauses."""
    if max_words <= 1 or not spans:
        return spans
    grouped: list[tuple[str, int, int]] = []
    cur_words: list[str] = []
    cur_s = 0
    cur_e = 0
    for text, ws, we in spans:
        if not cur_words:
            cur_words = [text]
            cur_s, cur_e = ws, we
            continue
        gap = ws - cur_e
        if len(cur_words) < max_words and gap < max_bridge_pause_ms:
            cur_words.append(text)
            cur_e = max(cur_e, we)
        else:
            grouped.append((" ".join(cur_words), cur_s, cur_e))
            cur_words = [text]
            cur_s, cur_e = ws, we
    if cur_words:
        grouped.append((" ".join(cur_words), cur_s, cur_e))
    return grouped


@dataclass
class WordSpan:
    """Single aligned word with millisecond timing."""

    text: str
    start_ms: int
    end_ms: int


@dataclass
class WordGroup:
    """A sentence or phrase displayed together with per-word timestamps."""

    words: list[WordSpan]
    start_ms: int
    end_ms: int


def _extract_envelope_context(
    audio_path: Optional[str],
    *,
    audio_sync: bool,
    max_duration_s: Optional[float],
    frame_ms: int,
    cancel_check: Optional[Callable[[], bool]],
) -> tuple[bool, list[float], list[float], float, float]:
    rms: list[float] = []
    db: list[float] = []
    if audio_sync and audio_path and os.path.exists(audio_path):
        try:
            rms, db = extract_speech_envelope(
                audio_path,
                max_duration_s=(max_duration_s + 1.0) if max_duration_s else None,
                frame_ms=frame_ms,
                cancel_check=cancel_check,
            )
        except Exception as exc:
            _log.warning(
                "Speech envelope extraction failed for %s; falling back to syllable timing: %s",
                audio_path,
                exc,
            )
            rms, db = [], []

    use_waveform = bool(rms and db)
    if not use_waveform:
        return False, [], [], -40.0, -36.0

    n_tot = len(db)
    noise_floor = _percentile(db, 10)
    speech_peak = _percentile(db, 95)
    thresh_db = max(-48.0, min(-28.0, noise_floor + 0.30 * (speech_peak - noise_floor)))
    min_peak_db = speech_peak - 24.0
    smooth = [
        sum(rms[max(0, i - 1) : min(n_tot, i + 2)]) / float(min(n_tot, i + 2) - max(0, i - 1))
        for i in range(n_tot)
    ]
    return True, db, smooth, thresh_db, min_peak_db


def _align_single_entry_spans(
    entry: SubtitleEntry,
    *,
    use_waveform: bool,
    db: list[float],
    smooth: list[float],
    thresh_db: float,
    min_peak_db: float,
    frame_ms: int,
) -> list[tuple[str, int, int]]:
    words = tokenize_entry(entry.text)
    if not words:
        return []
    s_ms = entry.start_ms()
    e_ms = entry.end_ms()
    if e_ms <= s_ms:
        return []

    if not use_waveform:
        return _split_syllable_fallback(words, s_ms, e_ms)

    n_tot = len(db)
    f0 = max(0, min(n_tot - 1, s_ms // frame_ms))
    f1 = max(f0 + 1, min(n_tot, (e_ms + frame_ms - 1) // frame_ms))
    seg_db = db[f0:f1]

    # Entry-local adaptive VAD threshold: rejects continuous ambient music / rain /
    # thunder tails inside stretched auto-SRT cues while preserving quiet syllables.
    seg_peak = _percentile(seg_db, 97)
    local_thresh = max(thresh_db, seg_peak - 11.5)
    local_min_peak = max(min_peak_db, seg_peak - 8.5)
    islands = _find_speech_islands(seg_db, local_thresh, local_min_peak)
    if not islands:
        islands = _find_speech_islands(seg_db, thresh_db, min_peak_db)
    if not islands:
        return _split_syllable_fallback(words, s_ms, e_ms)

    # Drop trailing islands separated by a long non-speech gap (>1.6s) that are
    # noticeably weaker than the entry's main speech peak (e.g. transition music/thunder).
    if len(islands) > 1:
        kept = [islands[0]]
        for isl in islands[1:]:
            gap_ms = (isl[0] - kept[-1][1]) * frame_ms
            isl_pk = max(seg_db[isl[0] : isl[1]])
            if gap_ms > 1600 and isl_pk < seg_peak - 4.0:
                continue
            kept.append(isl)
        islands = kept

    while len(islands) > len(words):
        best_g = min(range(len(islands) - 1), key=lambda idx: islands[idx + 1][0] - islands[idx][1])
        islands[best_g] = (islands[best_g][0], islands[best_g + 1][1])
        del islands[best_g + 1]

    weights = [estimate_word_weight(w) for w in words]
    groups = _partition_words_dp(words, weights, islands)

    out: list[tuple[str, int, int]] = []
    for (ia, ib), w_idxs in zip(islands, groups):
        if not w_idxs:
            continue
        abs_a = f0 + ia
        abs_b = f0 + ib
        seg_s = max(s_ms, abs_a * frame_ms - 20)
        seg_e = min(e_ms, abs_b * frame_ms + 10)
        if seg_e <= seg_s:
            seg_e = seg_s + len(w_idxs) * 10

        if len(w_idxs) == 1:
            out.append((words[w_idxs[0]], seg_s, seg_e))
            continue

        sub_w = [weights[idx] for idx in w_idxs]
        tot_sub = sum(sub_w) or 1.0
        seg_dur = seg_e - seg_s
        min_w = min(80, max(1, seg_dur // len(w_idxs)))
        cuts = [seg_s]
        acc = 0.0
        for k in range(len(w_idxs) - 1):
            acc += sub_w[k]
            nom = seg_s + seg_dur * (acc / tot_sub)
            local_dur = seg_dur * (min(sub_w[k], sub_w[k + 1]) / tot_sub)
            win_ms = min(85.0, max(30.0, 0.35 * local_dur))
            lo_f = max(abs_a + 1, int((nom - win_ms) / frame_ms))
            hi_f = min(abs_b - 1, int((nom + win_ms) / frame_ms))
            if hi_f > lo_f:
                win = smooth[lo_f : hi_f + 1]
                mx = max(win) + 1e-9
                best_f = lo_f
                best_sc = 1e9
                L = len(win)
                for idx_w, val in enumerate(win):
                    rel = -1.0 + 2.0 * idx_w / max(1, L - 1)
                    sc = (val / mx) + 0.18 * rel * rel
                    if sc < best_sc:
                        best_sc = sc
                        best_f = lo_f + idx_w
                nom = best_f * frame_ms
            nom = max(cuts[-1] + min_w, min(seg_e - min_w * (len(w_idxs) - 1 - k), nom))
            cuts.append(int(round(nom)))
        cuts.append(seg_e)

        for k, idx in enumerate(w_idxs):
            ws = cuts[k]
            we = max(ws + 1, cuts[k + 1])
            out.append((words[idx], ws, we))
    return out


def _split_spans_into_chunks(
    spans: list[tuple[str, int, int]],
    max_words: int,
) -> list[list[tuple[str, int, int]]]:
    """Split a long list of word spans into natural chunks of <= `max_words`,
    preferring splits at punctuation or the longest inter-word speech pause."""
    if not spans:
        return []
    if max_words <= 0 or len(spans) <= max_words:
        return [spans]

    chunks: list[list[tuple[str, int, int]]] = []
    pos = 0
    n = len(spans)
    while pos < n:
        rem = n - pos
        if rem <= max_words:
            chunks.append(spans[pos:n])
            break
        # Search for a natural split point in [max(2, max_words // 2), max_words]
        lo = max(2, max_words // 2)
        hi = max_words
        best_cut = pos + max_words
        best_score = -1e9
        for length in range(lo, hi + 1):
            cut_idx = pos + length
            if cut_idx >= n:
                best_cut = n
                break
            prev_txt, _ps, prev_e = spans[cut_idx - 1]
            _nt, next_s, _ne = spans[cut_idx]
            pause_ms = max(0, next_s - prev_e)
            punct_bonus = 0.0
            if _MAJOR_PUNCT_RE.search(prev_txt):
                punct_bonus = 600.0
            elif _MINOR_PUNCT_RE.search(prev_txt):
                punct_bonus = 300.0
            # Slight preference for balanced / fuller chunks when no pause or punctuation
            fill_bonus = (length / float(max_words)) * 60.0
            score = punct_bonus + min(400.0, float(pause_ms)) + fill_bonus
            if score > best_score:
                best_score = score
                best_cut = cut_idx
        chunks.append(spans[pos:best_cut])
        pos = best_cut
    return chunks


def _finalize_word_group(
    raw_spans: list[tuple[str, int, int]],
    *,
    uppercase: bool,
    strip_punct: bool,
) -> Optional[WordGroup]:
    words: list[WordSpan] = []
    for txt, ws, we in raw_spans:
        formatted = format_caption_text(txt, uppercase=uppercase, strip_punct=strip_punct)
        if not formatted:
            continue
        s = max(0, int(ws))
        e = max(s + 1, int(we))
        words.append(WordSpan(text=formatted, start_ms=s, end_ms=e))
    if not words:
        return None
    # Bridge/clamp consecutive words inside the same group so there is never an
    # empty-box flicker on intra-sentence pauses (>=250ms) and never double-drawn
    # overlapping text when word-level SRT cues overlap.
    for i in range(len(words) - 1):
        nxt_s = max(words[i].start_ms + 1, words[i + 1].start_ms)
        words[i + 1].start_ms = nxt_s
        if words[i + 1].end_ms <= nxt_s:
            words[i + 1].end_ms = nxt_s + 1
        words[i].end_ms = nxt_s
    return WordGroup(
        words=words,
        start_ms=words[0].start_ms,
        end_ms=max(words[-1].end_ms, words[0].start_ms + 1),
    )


def _clamp_non_overlapping_groups(groups: list[WordGroup]) -> list[WordGroup]:
    """Ensure consecutive WordGroups never overlap on screen (matches 60s Preview)."""
    if len(groups) <= 1:
        return groups
    groups.sort(key=lambda g: (g.start_ms, g.end_ms))
    cleaned: list[WordGroup] = []
    for grp in groups:
        if cleaned and grp.start_ms < cleaned[-1].end_ms:
            prev = cleaned[-1]
            cut = max(prev.start_ms + 1, grp.start_ms)
            prev.end_ms = cut
            trimmed = []
            for w in prev.words:
                if w.start_ms >= cut:
                    break
                trimmed.append(WordSpan(text=w.text, start_ms=w.start_ms, end_ms=min(w.end_ms, cut)))
            if trimmed:
                prev.words = trimmed
                prev.end_ms = max(prev.start_ms + 1, trimmed[-1].end_ms)
            else:
                cleaned.pop()
        if grp.end_ms > grp.start_ms and grp.words:
            cleaned.append(grp)
    return cleaned


def align_entries_to_word_groups(
    entries: list[SubtitleEntry],
    *,
    audio_path: Optional[str] = None,
    max_words_per_group: int = 0,
    uppercase: bool = False,
    strip_punct: bool = False,
    audio_sync: bool = True,
    max_duration_s: Optional[float] = None,
    frame_ms: int = 10,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> list[WordGroup]:
    """Align SRT entries into sentence/phrase `WordGroup`s with per-word timestamps.

    Used by `highlight` (Active Word Highlight) and `accumulate` (Word-by-Word Reveal).
    Works seamlessly on both sentence-level SRTs and already word-level SRTs.
    """
    if not entries:
        return []

    if max_duration_s is not None and max_duration_s > 0:
        limit_ms = int(max_duration_s * 1000)
        work_entries = [e for e in entries if e.start_ms() < limit_ms]
    else:
        work_entries = entries

    if not work_entries:
        return []

    req_max = max(0, int(max_words_per_group or 0))
    groups_out: list[WordGroup] = []

    # 1. Word-level SRT input (e.g. Whisper/CapCut): regroup into readable phrases
    if is_already_word_level(work_entries):
        eff_max = req_max if req_max > 0 else 6
        cur: list[tuple[str, int, int]] = []
        for e in work_entries:
            if cancel_check and cancel_check():
                break
            toks = tokenize_entry(e.text)
            if not toks:
                continue
            s_ms, e_ms = e.start_ms(), e.end_ms()
            if e_ms <= s_ms:
                continue
            # Split before adding if a long pause occurred
            if cur and (s_ms - cur[-1][2]) > 450:
                g = _finalize_word_group(cur, uppercase=uppercase, strip_punct=strip_punct)
                if g:
                    groups_out.append(g)
                cur = []
            # Preserve multiple tokens if a rare cue has 2 words
            if len(toks) == 1:
                cur.append((toks[0], s_ms, e_ms))
            else:
                cur.extend(_split_syllable_fallback(toks, s_ms, e_ms))
            hit_end_punct = bool(_MAJOR_PUNCT_RE.search(cur[-1][0]))
            if hit_end_punct or len(cur) >= eff_max:
                g = _finalize_word_group(cur, uppercase=uppercase, strip_punct=strip_punct)
                if g:
                    groups_out.append(g)
                cur = []
        if cur:
            g = _finalize_word_group(cur, uppercase=uppercase, strip_punct=strip_punct)
            if g:
                groups_out.append(g)
        return _clamp_non_overlapping_groups(groups_out)

    # 2. Sentence-level SRT input: extract speech envelope & align per entry
    use_waveform, db, smooth, thresh_db, min_peak_db = _extract_envelope_context(
        audio_path,
        audio_sync=audio_sync,
        max_duration_s=max_duration_s,
        frame_ms=frame_ms,
        cancel_check=cancel_check,
    )

    cap = req_max if req_max > 0 else 14
    for e in work_entries:
        if cancel_check and cancel_check():
            break
        entry_spans = _align_single_entry_spans(
            e,
            use_waveform=use_waveform,
            db=db,
            smooth=smooth,
            thresh_db=thresh_db,
            min_peak_db=min_peak_db,
            frame_ms=frame_ms,
        )
        for chunk in _split_spans_into_chunks(entry_spans, cap):
            g = _finalize_word_group(chunk, uppercase=uppercase, strip_punct=strip_punct)
            if g:
                groups_out.append(g)
    return _clamp_non_overlapping_groups(groups_out)


def align_entries_to_words(
    entries: list[SubtitleEntry],
    audio_path: Optional[str] = None,
    *,
    max_words: int = 1,
    uppercase: bool = True,
    strip_punct: bool = True,
    audio_sync: bool = True,
    max_duration_s: Optional[float] = None,
    frame_ms: int = 10,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> list[SubtitleEntry]:
    """Convert SRT entries into speech-synced One-Word (or N-word) SubtitleEntry cues."""
    if not entries:
        return []

    max_words = max(1, min(3, int(max_words)))

    # Filter to max_duration_s window when aligning for 60s preview
    if max_duration_s is not None and max_duration_s > 0:
        limit_ms = int(max_duration_s * 1000)
        work_entries = [e for e in entries if e.start_ms() < limit_ms]
    else:
        work_entries = entries

    if not work_entries:
        return []

    # 1. Pass-through if input SRT is already word-level
    if is_already_word_level(work_entries):
        raw_spans = [
            (e.text, e.start_ms(), e.end_ms())
            for e in work_entries
            if tokenize_entry(e.text)
        ]
        grouped = _group_word_spans(raw_spans, max_words)
        return _finalize_entries(grouped, uppercase=uppercase, strip_punct=strip_punct)

    # 2. Extract speech envelope if audio_sync is enabled
    use_waveform, db, smooth, thresh_db, min_peak_db = _extract_envelope_context(
        audio_path,
        audio_sync=audio_sync,
        max_duration_s=max_duration_s,
        frame_ms=frame_ms,
        cancel_check=cancel_check,
    )

    raw_spans: list[tuple[str, int, int]] = []
    for e in work_entries:
        if cancel_check and cancel_check():
            break
        raw_spans.extend(
            _align_single_entry_spans(
                e,
                use_waveform=use_waveform,
                db=db,
                smooth=smooth,
                thresh_db=thresh_db,
                min_peak_db=min_peak_db,
                frame_ms=frame_ms,
            )
        )

    # Bridge tiny inter-word gaps (< 80 ms) to eliminate 1-frame flicker
    bridged = list(raw_spans)
    for i in range(len(bridged) - 1):
        txt, ws, we = bridged[i]
        nxt_s = bridged[i + 1][1]
        gap = nxt_s - we
        if 0 < gap < 80:
            bridged[i] = (txt, ws, nxt_s)

    grouped = _group_word_spans(bridged, max_words)
    return _finalize_entries(grouped, uppercase=uppercase, strip_punct=strip_punct)


def _finalize_entries(
    spans: list[tuple[str, int, int]],
    *,
    uppercase: bool,
    strip_punct: bool,
) -> list[SubtitleEntry]:
    result: list[SubtitleEntry] = []
    idx = 1
    for text, ws, we in spans:
        formatted = format_caption_text(text, uppercase=uppercase, strip_punct=strip_punct)
        if not formatted:
            continue
        result.append(SubtitleEntry(
            index=idx,
            start_time=ms_to_srt(max(0, ws)),
            end_time=ms_to_srt(max(ws + 1, we)),
            text=formatted,
        ))
        idx += 1
    return result
