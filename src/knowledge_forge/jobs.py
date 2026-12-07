"""Asynchronous job manager & crash recovery (spec 1.2 #5, 2.1, 3.6, 5.0)."""

from __future__ import annotations

import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable

from knowledge_forge import SCHEMA_VERSION
from knowledge_forge.core import jsonio
from knowledge_forge.core.errors import KBError
from knowledge_forge.workspace import Workspace, now_iso

JOB_KINDS = {"ingest", "extraction", "tree_draft", "export", "reindex", "figure_render", "tts_render"}


class CancelToken:
    def __init__(self) -> None:
        self._ev = threading.Event()

    def cancel(self) -> None:
        self._ev.set()

    @property
    def cancelled(self) -> bool:
        return self._ev.is_set()

    def check(self) -> None:
        if self._ev.is_set():
            raise JobCancelled()


class JobCancelled(Exception):
    pass


class JobManager:
    def __init__(self, ws: Workspace):
        self.ws = ws
        self._lock = threading.RLock()
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="kb-job")
        self._active_by_kind: dict[str, str] = {}
        self._futures: dict[str, Future] = {}
        self._tokens: dict[str, CancelToken] = {}

    def recover_crashed_jobs(self) -> int:
        """Spec 2.1: mark any leftover RUNNING/QUEUED jobs on disk as FAILED (resumable=true)."""
        if not self.ws.initialized:
            return 0
        jobs_dir = self.ws.p("jobs")
        if not jobs_dir.exists():
            return 0
        count = 0
        for p in jobs_dir.glob("job_*.json"):
            rec = jsonio.read_json(p)
            if isinstance(rec, dict) and rec.get("status") in ("RUNNING", "QUEUED"):
                rec["status"] = "FAILED"
                rec["resumable"] = True
                rec["error"] = {"code": "INTERNAL", "message": "守护进程上次异常中断，可重新调用对应工具断点续跑"}
                rec["updated_at"] = now_iso()
                jsonio.write_json(p, rec)
                count += 1
        # Also recover project stage if stuck in INGESTING
        proj = self.ws.load_project()
        if proj.get("stage") == "INGESTING":
            proj["stage"] = "INGESTED" if proj.get("sources") else "INIT"
            self.ws.save_project(proj)
        return count

    def _job_path(self, job_id: str):
        return self.ws.p("jobs", f"{job_id}.json")

    def get_job(self, job_id: str) -> dict[str, Any]:
        rec = jsonio.read_json(self._job_path(job_id))
        if not rec:
            raise KBError("NOT_FOUND", f"任务 {job_id!r} 不存在")
        return rec

    def running_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            out: list[dict[str, Any]] = []
            for jid in list(self._active_by_kind.values()):
                rec = jsonio.read_json(self._job_path(jid))
                if rec and rec.get("status") in ("QUEUED", "RUNNING"):
                    out.append(
                        {
                            "job_id": rec["job_id"],
                            "kind": rec["kind"],
                            "status": rec["status"],
                            "progress": rec["progress"],
                        }
                    )
            return out

    def has_active_jobs(self) -> bool:
        with self._lock:
            return len(self._active_by_kind) > 0

    def ensure_not_running(self, kind: str) -> None:
        with self._lock:
            existing = self._active_by_kind.get(kind)
            if existing is not None:
                erec = jsonio.read_json(self._job_path(existing))
                if erec and erec.get("status") in ("QUEUED", "RUNNING"):
                    raise KBError(
                        "JOB_RUNNING",
                        f"同类任务 ({kind}) 已在运行: {existing}",
                        hint=f"请通过 kb_job_status 查询 {existing}",
                    )
                self._active_by_kind.pop(kind, None)

    def update_progress(self, job_id: str, done: int, total: int, unit: str = "items", message: str = "") -> None:
        with self._lock:
            rec = jsonio.read_json(self._job_path(job_id))
            if not rec or rec.get("status") not in ("QUEUED", "RUNNING"):
                return
            rec["progress"] = {"done": done, "total": total, "unit": unit, "message": message}
            rec["updated_at"] = now_iso()
            jsonio.write_json(self._job_path(job_id), rec)

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            rec = self.get_job(job_id)
            tok = self._tokens.get(job_id)
            if tok:
                tok.cancel()
            if rec["status"] in ("QUEUED", "RUNNING"):
                rec["status"] = "CANCELLED"
                rec["updated_at"] = now_iso()
                jsonio.write_json(self._job_path(job_id), rec)
                for k, v in list(self._active_by_kind.items()):
                    if v == job_id:
                        self._active_by_kind.pop(k, None)
        # Wait briefly for worker cleanup if running
        fut = self._futures.get(job_id)
        if fut is not None:
            try:
                fut.result(timeout=1.5)
            except Exception:
                pass
        return self.get_job(job_id)

    def submit_or_run(
        self,
        kind: str,
        fn: Callable[[str, CancelToken], dict[str, Any]],
        *,
        total: int = 1,
        unit: str = "steps",
        resumable: bool = True,
        sync_wait_s: float = 9.0,
        on_cancel_or_fail: Callable[[], None] | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        """Run ``fn(job_id, cancel_token)``.

        * Rejects with ``JOB_RUNNING`` if another job of ``kind`` is active.
        * Waits up to ``sync_wait_s`` (< 10s). If done in time, returns ``(True, result)``
          (or re-raises ``KBError`` on failure).
        * Otherwise returns ``(False, {"job_id": job_id, "status": "RUNNING"})``.
        """
        assert kind in JOB_KINDS, kind
        with self._lock:
            existing = self._active_by_kind.get(kind)
            if existing is not None:
                erec = jsonio.read_json(self._job_path(existing))
                if erec and erec.get("status") in ("QUEUED", "RUNNING"):
                    raise KBError(
                        "JOB_RUNNING",
                        f"同类任务 ({kind}) 已在运行: {existing}",
                        hint=f"请通过 kb_job_status 查询 {existing}",
                    )
                self._active_by_kind.pop(kind, None)

            job_id = self.ws.next_seq("job")
            now = now_iso()
            rec: dict[str, Any] = {
                "schema_version": SCHEMA_VERSION,
                "job_id": job_id,
                "kind": kind,
                "status": "RUNNING",
                "progress": {"done": 0, "total": max(1, total), "unit": unit, "message": "启动中"},
                "resumable": resumable,
                "created_at": now,
                "updated_at": now,
            }
            jsonio.write_json(self._job_path(job_id), rec)
            token = CancelToken()
            self._active_by_kind[kind] = job_id
            self._tokens[job_id] = token

        done_ev = threading.Event()
        holder: dict[str, Any] = {}

        def _worker() -> None:
            try:
                res = fn(job_id, token)
                token.check()
                with self._lock:
                    cur = jsonio.read_json(self._job_path(job_id)) or rec
                    if cur.get("status") == "CANCELLED":
                        if on_cancel_or_fail:
                            on_cancel_or_fail()
                        return
                    cur["status"] = "SUCCEEDED"
                    cur["progress"] = {
                        "done": cur["progress"]["total"],
                        "total": cur["progress"]["total"],
                        "unit": unit,
                        "message": "已完成",
                    }
                    cur["result"] = res
                    cur["updated_at"] = now_iso()
                    jsonio.write_json(self._job_path(job_id), cur)
                holder["result"] = res
            except JobCancelled:
                if on_cancel_or_fail:
                    on_cancel_or_fail()
                with self._lock:
                    cur = jsonio.read_json(self._job_path(job_id)) or rec
                    cur["status"] = "CANCELLED"
                    cur["updated_at"] = now_iso()
                    jsonio.write_json(self._job_path(job_id), cur)
            except KBError as e:
                if on_cancel_or_fail:
                    on_cancel_or_fail()
                holder["kberror"] = e
                with self._lock:
                    cur = jsonio.read_json(self._job_path(job_id)) or rec
                    cur["status"] = "FAILED"
                    cur["error"] = e.to_error()
                    cur["updated_at"] = now_iso()
                    jsonio.write_json(self._job_path(job_id), cur)
            except Exception as e:
                if on_cancel_or_fail:
                    on_cancel_or_fail()
                err = KBError("INTERNAL", str(e))
                holder["kberror"] = err
                with self._lock:
                    cur = jsonio.read_json(self._job_path(job_id)) or rec
                    cur["status"] = "FAILED"
                    cur["error"] = err.to_error()
                    cur["updated_at"] = now_iso()
                    jsonio.write_json(self._job_path(job_id), cur)
            finally:
                with self._lock:
                    if self._active_by_kind.get(kind) == job_id:
                        self._active_by_kind.pop(kind, None)
                    self._tokens.pop(job_id, None)
                done_ev.set()

        fut = self._pool.submit(_worker)
        self._futures[job_id] = fut

        finished = done_ev.wait(timeout=max(0.0, sync_wait_s))
        if not finished:
            return False, {"job_id": job_id, "status": "RUNNING"}
        if "kberror" in holder:
            raise holder["kberror"]
        cur = self.get_job(job_id)
        if cur["status"] == "CANCELLED":
            return False, {"job_id": job_id, "status": "CANCELLED"}
        return True, holder.get("result", cur.get("result") or {})

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False)
