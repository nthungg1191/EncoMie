"""
Qt Worker thread for running render jobs without blocking the UI.
Supports concurrent rendering of multiple video pairs.
"""

import copy
import logging
import os
import shutil
import tempfile
import threading
import time
from typing import Callable, Optional

from PyQt6.QtCore import QThread, pyqtSignal
from core.video_processor import FilePair, RenderConfig, render_pair, build_pairs

logger = logging.getLogger(__name__)


class SingleRenderJob(threading.Thread):
    """Plain worker thread executing a single render_pair() job."""

    def __init__(
        self,
        pair: FilePair,
        config: RenderConfig,
        batch_index: int,
        total: int,
        remaining_jobs: int,
        on_progress: Callable[[str, float, str], None],
        on_log: Callable[[str], None],
        on_finished: Callable[[str, str, str, "SingleRenderJob"], None],
        is_paused: Callable[[], bool],
        reserved_quota: bool = False,
        reserved_quota_key: str = "",
    ):
        super().__init__(name=f"RenderJob-{pair.index}", daemon=False)
        self.pair = pair
        self.config = config
        self.batch_index = batch_index
        self.total = total
        self.remaining_jobs = remaining_jobs
        self.reserved_quota = reserved_quota
        self.reserved_quota_key = reserved_quota_key
        self._on_progress = on_progress
        self._on_log = on_log
        self._on_finished = on_finished
        self._is_paused = is_paused
        self._abort_event = threading.Event()

    def abort(self):
        self._abort_event.set()

    def run(self):
        def _progress(pct, msg, _batch=self.batch_index, _total=self.total, _pair_idx=self.pair.index):
            if self._abort_event.is_set():
                raise InterruptedError("Render đã bị dừng")
            # Replace [pair.index] with [batch/total] for correct progress display
            msg_with_batch = msg.replace(f"[{_pair_idx}]", f"[{_batch}/{_total}]")
            self._on_progress(_pair_idx, pct, msg_with_batch)

        def _log(line):
            self._on_log(line)

        try:
            out = render_pair(
                self.pair,
                self.config,
                _progress,
                _log,
                should_abort=self._abort_event.is_set,
                is_paused=self._is_paused,
                remaining_jobs=self.remaining_jobs,
            )
            self._on_finished(self.pair.index, "done", out, self)
        except InterruptedError:
            self._on_finished(self.pair.index, "aborted", "Đã dừng", self)
        except Exception as e:
            self._on_finished(self.pair.index, "error", str(e), self)


class RenderWorker(QThread):
    # Public Signals (matched with MainWindow slots)
    progress = pyqtSignal(float, str)       # unified percent, message
    log_line = pyqtSignal(str)              # raw ffmpeg log line
    pair_done = pyqtSignal(str, str)        # index, output_path
    pair_error = pyqtSignal(str, str)       # index, error_message
    all_done = pyqtSignal(int, int)         # success_count, error_count
    license_expired = pyqtSignal(str)       # license expired during batch queue
    quota_exceeded = pyqtSignal(str)        # daily Free-plan render quota reached
    stopped = pyqtSignal()
    paused = pyqtSignal()
    resumed = pyqtSignal()

    def __init__(self, pairs: list[FilePair], config: RenderConfig, parent=None):
        super().__init__(parent)
        self.pairs = list(pairs)
        self.config = config

        # Synchronization for cross-thread control (UI thread <-> RenderWorker <-> SingleRenderJob)
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._abort = False
        self._paused = False
        self._drain_reason: Optional[str] = None
        self._drain_message: str = ""

        # Shared state guarded by self._lock
        self._active_jobs: dict[str, SingleRenderJob] = {}
        self._finished_queue: list[tuple[str, str, str, SingleRenderJob]] = []
        self._job_progress: dict[str, float] = {}
        self._job_messages: dict[str, str] = {}
        self._completed_pairs: set[str] = set()
        self._last_progress_emit = 0.0

        # Worker-thread-only scheduling state
        self._pending_pairs: list[FilePair] = list(self.pairs)
        self._total = len(self.pairs)
        self._success = 0
        self._errors = 0
        self._license_mgr = None
        self._last_license_check = 0.0
        self._entitlements = None      # core.entitlements.Entitlements, refreshed with the license check
        self._license_key = ""         # active key, for scoping the render quota

    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    def abort(self):
        with self._cond:
            self._abort = True
            self._paused = False
            jobs_to_abort = list(self._active_jobs.values())
            self._cond.notify_all()
        for job in jobs_to_abort:
            job.abort()

    def drain_for_maintenance(self, message: str = ""):
        """Stop launching new videos from the queue while letting in-progress videos finish cleanly."""
        with self._cond:
            if not self._drain_reason:
                self._drain_reason = "maintenance"
                self._drain_message = str(message or "").strip()
                self._cond.notify_all()

    def pause(self):
        should_emit = False
        with self._cond:
            if not self._paused and not self._abort:
                self._paused = True
                self._cond.notify_all()
                should_emit = True
        if should_emit:
            self.paused.emit()

    def resume(self):
        should_emit = False
        with self._cond:
            if self._paused:
                self._paused = False
                self._cond.notify_all()
                should_emit = True
        if should_emit:
            self.resumed.emit()

    def run(self):
        with self._lock:
            self._active_jobs.clear()
            self._finished_queue.clear()
            self._job_progress.clear()
            self._job_messages.clear()
            self._completed_pairs.clear()
            self._last_progress_emit = 0.0
            aborted_before_start = self._abort

        self._success = 0
        self._errors = 0
        self._pending_pairs = list(self.pairs)
        self._total = len(self.pairs)
        self._last_license_check = 0.0
        self._entitlements = None
        self._license_key = ""

        if aborted_before_start:
            self.stopped.emit()
            return

        # If empty queue, exit immediately
        if not self.pairs:
            self.all_done.emit(0, 0)
            return

        # Ultra Turbo strictly locks this instance to 1 concurrent FFmpeg stream
        if getattr(self.config, "ultra_turbo", False):
            max_concurrent = 1
        else:
            max_concurrent = max(1, int(getattr(self.config, "max_concurrent_renders", 2) or 1))
        stop_reason: Optional[str] = None
        stop_message = ""

        # Create batch-scoped cache directory (shared across all videos & chunks in this run)
        batch_cache_dir = tempfile.mkdtemp(prefix=f"encomie_batch_cache_{os.getpid()}_")
        prev_batch_cache = getattr(self.config, "batch_cache_dir", None)
        self.config.batch_cache_dir = batch_cache_dir

        try:
            while True:
                # 1. Drain completed job notifications and join threads on this worker thread
                with self._cond:
                    finished_batch = list(self._finished_queue)
                    self._finished_queue.clear()

                if finished_batch:
                    for idx, status, payload, job_thread in finished_batch:
                        job_thread.join()
                        with self._lock:
                            self._active_jobs.pop(idx, None)
                            if status != "aborted":
                                self._completed_pairs.add(idx)
                                self._job_progress[idx] = 100.0

                        if status == "done":
                            self._success += 1
                            self.pair_done.emit(idx, payload)
                        elif status == "error":
                            if getattr(job_thread, "reserved_quota", False):
                                self._refund_quota(
                                    f"pair #{idx} failed",
                                    license_key=getattr(job_thread, "reserved_quota_key", self._license_key),
                                )
                            self._errors += 1
                            self.pair_error.emit(idx, payload)
                        elif status == "aborted":
                            if getattr(job_thread, "reserved_quota", False):
                                self._refund_quota(
                                    f"pair #{idx} aborted",
                                    license_key=getattr(job_thread, "reserved_quota_key", self._license_key),
                                )
                    if any(st != "aborted" for _i, st, _p, _t in finished_batch):
                        self._emit_unified_progress(force=True)

                with self._lock:
                    aborted_now = self._abort
                    paused_now = self._paused
                    drain_reason = self._drain_reason
                    drain_message = self._drain_message
                    active_count = len(self._active_jobs)
                    jobs_to_abort = list(self._active_jobs.values()) if aborted_now else []

                if aborted_now:
                    self._pending_pairs.clear()
                    for job in jobs_to_abort:
                        job.abort()
                elif drain_reason is not None and stop_reason is None:
                    stop_reason = drain_reason
                    stop_message = drain_message
                    skipped_cnt = len(self._pending_pairs)
                    self._pending_pairs.clear()
                    if skipped_cnt > 0:
                        self.log_line.emit(
                            f"⚠️ Bảo trì hệ thống (HARD): đang hoàn tất video chạy dở và tạm dừng {skipped_cnt} video còn lại trong hàng chờ."
                        )

                # 2. Launch new jobs when allowed and concurrency slots are available
                if (
                    not aborted_now
                    and stop_reason is None
                    and not paused_now
                    and self._pending_pairs
                    and active_count < max_concurrent
                ):
                    gate_reason, gate_msg = self._refresh_license_and_entitlements()
                    if gate_reason is not None:
                        stop_reason = gate_reason
                        stop_message = gate_msg
                        self._pending_pairs.clear()
                    else:
                        launch_reason, launch_msg = self._launch_available_jobs(max_concurrent)
                        if launch_reason is not None:
                            stop_reason = launch_reason
                            stop_message = launch_msg
                            self._pending_pairs.clear()

                # 3. Check clean exit condition or wait for job completion / control event
                with self._cond:
                    if self._finished_queue:
                        continue
                    active_count = len(self._active_jobs)
                    aborted_now = self._abort

                    if active_count == 0 and (aborted_now or stop_reason is not None or not self._pending_pairs):
                        break

                    if aborted_now:
                        jobs_to_abort = list(self._active_jobs.values())
                    else:
                        jobs_to_abort = []

                    if not jobs_to_abort:
                        self._cond.wait(timeout=0.5)

                if jobs_to_abort:
                    for job in jobs_to_abort:
                        job.abort()
                    with self._cond:
                        if not self._finished_queue:
                            self._cond.wait(timeout=0.2)
        finally:
            self.config.batch_cache_dir = prev_batch_cache
            shutil.rmtree(batch_cache_dir, ignore_errors=True)

        with self._lock:
            final_aborted = self._abort

        if final_aborted:
            self.stopped.emit()
        elif stop_reason == "license_expired":
            self.license_expired.emit(stop_message)
        elif stop_reason == "quota_exceeded":
            self.quota_exceeded.emit(stop_message)
        else:
            self.all_done.emit(self._success, self._errors)

    def _refund_quota(self, reason: str, license_key: Optional[str] = None) -> None:
        """Refund a previously reserved daily render quota slot."""
        key = self._license_key if license_key is None else license_key
        try:
            from core.render_quota import release_render
            new_count = release_render(key)
            logger.info("[RenderWorker] Refunded render quota slot (%s); today's count=%s", reason, new_count)
        except Exception as e:
            logger.warning("[RenderWorker] Failed to refund render quota slot (%s): %s", reason, e)

    def _refresh_license_and_entitlements(self) -> tuple[Optional[str], str]:
        """Run fail-closed license verification and core entitlement clamping on RenderWorker's thread."""
        now = time.monotonic()
        if self._entitlements is None or (now - self._last_license_check > 60):
            self._last_license_check = now
            try:
                from core.license_manager import LicenseManager
                from core.entitlements import apply_to_render_config

                if self._license_mgr is None:
                    self._license_mgr = LicenseManager()
                info = self._license_mgr.check_license(force_refresh=False)
                if not info.is_valid:
                    raw = info.raw_data if isinstance(getattr(info, "raw_data", None), dict) else {}
                    err_obj = raw.get("error") if isinstance(raw.get("error"), dict) else {}
                    detail = str(err_obj.get("message") or "").strip()
                    status_name = getattr(getattr(info, "status", None), "value", str(getattr(info, "status", "unknown")))
                    logger.warning("[RenderWorker] License check failed (status=%s): %s", status_name, detail or "invalid")
                    msg = (
                        f"Xác thực bản quyền thất bại ({status_name}): {detail} "
                        "Video đang chạy dở sẽ hoàn tất, nhưng các video còn lại trong hàng chờ đã bị ngắt."
                        if detail
                        else "Thời hạn bản quyền đã kết thúc hoặc bản quyền không hợp lệ. "
                        "Video đang chạy dở sẽ hoàn tất, nhưng các video còn lại trong hàng chờ đã bị ngắt."
                    )
                    return "license_expired", msg

                self._entitlements = apply_to_render_config(self.config, info)
                self._license_key = getattr(info, "key", "") or ""
            except Exception as e:
                logger.exception("[RenderWorker] License/entitlement check raised exception; failing closed.")
                return (
                    "license_expired",
                    f"Không thể xác thực bản quyền ({e}). Video đang chạy dở sẽ hoàn tất, "
                    "nhưng các video còn lại trong hàng chờ đã bị ngắt.",
                )

        return None, ""

    def _launch_available_jobs(self, max_concurrent: int) -> tuple[Optional[str], str]:
        started = 0
        while self._pending_pairs:
            if started > 0:
                # Stagger concurrent launches slightly (250 ms) so N ffmpeg
                # processes don't spike Disk I/O, RAM, and NVENC init on the
                # exact same millisecond.
                deadline = time.monotonic() + 0.25
                with self._cond:
                    while not self._abort and not self._paused:
                        rem = deadline - time.monotonic()
                        if rem <= 0:
                            break
                        self._cond.wait(timeout=rem)
                    if self._abort or self._paused:
                        break

            with self._cond:
                if self._abort or self._paused:
                    break
                active_now = len(self._active_jobs)
                if active_now >= max_concurrent or not self._pending_pairs:
                    break

            # Reserve daily quota slot atomically BEFORE launching each job
            reserved_quota = False
            if self._entitlements is None:
                logger.error("[RenderWorker] Entitlements missing before job launch; failing closed.")
                return (
                    "license_expired",
                    "Không thể xác thực quyền sử dụng bản quyền. Video đang chạy dở sẽ hoàn tất, "
                    "nhưng các video còn lại trong hàng chờ đã bị ngắt.",
                )
            if self._entitlements.max_videos >= 0:
                try:
                    from core.render_quota import reserve_render
                    ok, used = reserve_render(self._entitlements.max_videos, self._license_key)
                except Exception as e:
                    logger.exception("[RenderWorker] Quota reservation failed; failing closed.")
                    return (
                        "quota_exceeded",
                        f"Không thể kiểm tra giới hạn render trong ngày ({e}). "
                        "Video đang chạy dở sẽ hoàn tất, nhưng các video còn lại trong hàng chờ đã bị ngắt.",
                    )
                if not ok:
                    logger.warning(
                        "[RenderWorker] Daily render quota exceeded (%s/%s)",
                        used,
                        self._entitlements.max_videos,
                    )
                    return (
                        "quota_exceeded",
                        f"Đã đạt giới hạn render trong ngày của gói Free ({used}/{self._entitlements.max_videos}). "
                        "Video đang chạy dở sẽ hoàn tất, nhưng các video còn lại trong hàng chờ đã bị ngắt. "
                        "Nâng cấp Pro để render không giới hạn.",
                    )
                reserved_quota = True
                logger.info(
                    "[RenderWorker] Reserved render quota slot (%s/%s)",
                    used,
                    self._entitlements.max_videos,
                )

            with self._cond:
                if self._abort or self._paused or len(self._active_jobs) >= max_concurrent or not self._pending_pairs:
                    should_refund = reserved_quota
                    job = None
                else:
                    should_refund = False
                    remaining_jobs = len(self._active_jobs) + len(self._pending_pairs)
                    pair = self._pending_pairs.pop(0)
                    batch_index = self._total - len(self._pending_pairs)

                    job = SingleRenderJob(
                        pair=pair,
                        config=copy.deepcopy(self.config),
                        batch_index=batch_index,
                        total=self._total,
                        remaining_jobs=remaining_jobs,
                        on_progress=self._on_job_progress,
                        on_log=self._on_job_log,
                        on_finished=self._on_job_finished,
                        is_paused=self.is_paused,
                        reserved_quota=reserved_quota,
                        reserved_quota_key=self._license_key,
                    )
                    self._active_jobs[pair.index] = job

            if should_refund:
                self._refund_quota("launch aborted/paused before start")
                break
            if job is None:
                break

            try:
                job.start()
            except Exception as e:
                logger.exception("[RenderWorker] Failed to start SingleRenderJob for pair #%s", job.pair.index)
                with self._lock:
                    self._active_jobs.pop(job.pair.index, None)
                if reserved_quota:
                    self._refund_quota(f"pair #{job.pair.index} thread start failed")
                self._errors += 1
                self.pair_error.emit(job.pair.index, str(e))
                continue

            started += 1

        return None, ""

    def _on_job_progress(self, idx: str, pct: float, msg: str):
        with self._lock:
            self._job_progress[idx] = pct
            self._job_messages[idx] = msg
            emit_args = self._build_unified_progress_locked(force=False)
        if emit_args is not None:
            self.progress.emit(*emit_args)

    def _on_job_log(self, line: str):
        self.log_line.emit(line)

    def _on_job_finished(self, idx: str, status: str, payload: str, job: SingleRenderJob):
        with self._cond:
            self._finished_queue.append((idx, status, payload, job))
            self._cond.notify_all()

    def _emit_unified_progress(self, force: bool = False):
        with self._lock:
            emit_args = self._build_unified_progress_locked(force=force)
        if emit_args is not None:
            self.progress.emit(*emit_args)

    def _build_unified_progress_locked(self, force: bool = False) -> Optional[tuple[float, str]]:
        # Throttle UI repaints to at most 4 Hz (250 ms) during active renders
        # so multi-stream FFmpeg stdout lines never flood the Qt event loop.
        now = time.monotonic()
        if not force and (now - self._last_progress_emit) < 0.25:
            return None
        self._last_progress_emit = now

        if self._total <= 0:
            return None

        # Calculate unified progress based on completed jobs and progress of active jobs
        total_pct_sum = 0.0
        for pair in self.pairs:
            if pair.index in self._completed_pairs:
                total_pct_sum += 100.0
            else:
                total_pct_sum += self._job_progress.get(pair.index, 0.0)

        unified_pct = total_pct_sum / self._total

        # Formulate a helpful status message
        active_msgs = []
        for idx in self._active_jobs:
            pct_val = self._job_progress.get(idx, 0.0)
            active_msgs.append(f"#{idx} ({pct_val:.0f}%)")

        status_msg = f"Đang render: {', '.join(active_msgs)} | Tổng: {unified_pct:.1f}%"
        return unified_pct, status_msg


class PairingWorker(QThread):
    """Quick worker to scan folders and build pairs (can be slow on network drives)."""
    done = pyqtSignal(list)      # list[FilePair]
    error = pyqtSignal(str)

    def __init__(self, audio_folder: str, srt_folder: str, parent=None):
        super().__init__(parent)
        self.audio_folder = audio_folder
        self.srt_folder = srt_folder

    def run(self):
        try:
            pairs = build_pairs(self.audio_folder, self.srt_folder)
            self.done.emit(pairs)
        except Exception as e:
            self.error.emit(str(e))
