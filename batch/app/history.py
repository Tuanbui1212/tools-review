"""Lịch sử chạy (`batch_runs`) và lịch hằng ngày của BT-01, BT-02, BT-03 (D080).

Mỗi giờ hẹn 1 dòng (code + scheduled_for duy nhất) nên không thể chạy trùng. Máy tắt qua giờ
chạy: khi bật lại, giờ hẹn GẦN NHẤT chưa xong được chạy bù; lỡ nhiều ngày cũng chỉ bù 1 lượt.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, insert, select, update

from app.audit import audit_run
from app.jobs.base import JobResult, SessionFactory
from app.tables import tables

JOB_LOCK_KEYS = {"BT-01": 74_000_101, "BT-02": 74_000_102, "BT-03": 74_000_103, "BT-04": 74_000_104}
ON_TIME = timedelta(minutes=10)  # chạy trễ hơn thế này thì ghi là chạy bù


def latest_slot(now: datetime, hour: int, tz: ZoneInfo) -> datetime:
    """Giờ hẹn gần nhất đã tới."""
    local = now.astimezone(tz)
    slot = local.replace(hour=hour, minute=0, second=0, microsecond=0)
    return slot if slot <= local else slot - timedelta(days=1)


class RunHistory:
    def __init__(self, sessions: SessionFactory, max_attempts: int, retry_minutes: int) -> None:
        self.sessions = sessions
        self.max_attempts = max_attempts
        self.retry_after = timedelta(minutes=retry_minutes)

    @contextmanager
    def exclusive(self, code: str):
        """Chỉ 1 process chạy 1 mã tại 1 thời điểm (batch nền và lệnh chạy tay)."""
        with self.sessions() as db:
            yield bool(db.scalar(select(func.pg_try_advisory_xact_lock(JOB_LOCK_KEYS[code]))))
            db.rollback()

    def close_interrupted(self, code: str, now: datetime) -> None:
        """Đang giữ khoá của mã này mà còn dòng "running" -> lượt đó đã bị ngắt giữa chừng."""
        with self.sessions() as db:
            r = tables(db)["batch_runs"]
            closed = db.execute(
                update(r)
                .where(r.c.code == code, r.c.status == "running")
                .values(
                    status="failed",
                    finished_at=now,
                    error="Bị ngắt giữa chừng (batch dừng đột ngột)",
                )
                .returning(r)
            ).all()
            for run in closed:
                audit_run(db, run)
            db.commit()

    def claim(self, code: str, slot: datetime, now: datetime) -> int | None:
        """Đăng ký chạy giờ hẹn `slot`. None: đã chạy xong / hết lượt thử / chưa tới lúc thử lại."""
        with self.sessions() as db:
            r = tables(db)["batch_runs"]
            row = db.execute(select(r).where(r.c.code == code, r.c.scheduled_for == slot)).first()
            if row is None:
                trigger = "schedule" if now - slot <= ON_TIME else "catch_up"
                run_id = self._insert(db, code, slot, trigger, now)
            else:
                if row.status not in ("failed", "partial") or row.attempt >= self.max_attempts:
                    return None
                if row.finished_at is not None and now - row.finished_at < self.retry_after:
                    return None
                run_id = row.id
                db.execute(
                    update(r)
                    .where(r.c.id == run_id)
                    .values(
                        status="running",
                        attempt=row.attempt + 1,
                        started_at=now,
                        finished_at=None,
                        error=None,
                    )
                )
            db.commit()
            return run_id

    def start_manual(self, code: str, now: datetime) -> int:
        with self.sessions() as db:
            run_id = self._insert(db, code, now, "manual", now)
            db.commit()
            return run_id

    @staticmethod
    def _insert(db, code: str, slot: datetime, trigger: str, now: datetime) -> int:
        r = tables(db)["batch_runs"]
        return db.scalar(
            insert(r)
            .values(
                code=code,
                scheduled_for=slot,
                trigger=trigger,
                status="running",
                attempt=1,
                started_at=now,
            )
            .returning(r.c.id)
        )

    def finish(
        self,
        run_id: int,
        status: str,
        now: datetime,
        summary: dict | None,
        error: str | None,
        *,
        audit: bool = True,
    ) -> None:
        with self.sessions() as db:
            self._finish(db, run_id, status, now, summary, error, audit=audit)
            db.commit()

    @staticmethod
    def _finish(db, run_id, status, now, summary, error, *, audit: bool) -> None:
        r = tables(db)["batch_runs"]
        run = db.execute(
            update(r)
            .where(r.c.id == run_id)
            .values(status=status, finished_at=now, summary=summary, error=error)
            .returning(r)
        ).one()
        if audit:
            audit_run(db, run)

    def record(
        self,
        code: str,
        started: datetime,
        finished: datetime,
        result: JobResult,
        *,
        audit: bool,
    ) -> None:
        """Ghi 1 dòng cho lượt BT-04 đã làm được việc (lượt không có gì thì không ghi).
        1 transaction: batch tắt giữa chừng không để lại dòng "running" mãi."""
        with self.sessions() as db:
            run_id = self._insert(db, code, started, "schedule", started)
            self._finish(
                db, run_id, result.status, finished, result.summary, result.error, audit=audit
            )
            db.commit()
