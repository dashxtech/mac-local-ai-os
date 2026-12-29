"""Background loop: record telemetry history, evaluate alerts, watch services,
roll up history and run scheduled backups."""
import asyncio
import time

from app.monitoring import alerts, backups, history, metrics, services


def _notify(title, body, level):
    from app.workflows import notify
    notify.notify(title, body, level=level, source="monitoring")


def _audit(event, details):
    from app.services import audit_log
    audit_log.record(event, details)


class Monitor:
    def __init__(self, app):
        self.app = app
        self.task = None
        self.engine = alerts.Engine(notify=_notify)
        self.last_backup = None
        self.status = {"started": None, "last_sample": None, "last_rollup": None, "errors": 0}
        backups.NOTIFY = _notify
        backups.AUDIT = _audit
        from app.usage import budgets, subscriptions
        budgets.NOTIFY = _notify
        subscriptions.NOTIFY = _notify
        self.reminded_on = None
        self.tested_newest = False

    def sample(self):
        st = self.app.state
        values = metrics.extract(getattr(st, "snapshot", None), st.native.snapshot() if getattr(st, "native", None) else {})
        values.update(services_values)
        history.record(values)
        self.engine.evaluate(values)
        self.status["last_sample"] = time.time()
        return values

    async def loop(self):
        self.status["started"] = time.time()
        last_rollup = last_svc = 0.0
        while True:
            try:
                period = float(history.settings()["sample_seconds"])
                now = time.time()
                if now - last_svc >= 30:
                    last_svc = now
                    vals = await services.watchdog(lambda v: services_values.update(v), _notify, _audit)
                    services_values.clear()          # a removed service leaves no old reading
                    services_values.update(vals or {})
                await asyncio.to_thread(self.sample)
                if now - last_rollup >= 60:
                    last_rollup = now
                    await asyncio.to_thread(history.rollup)
                    self.status["last_rollup"] = now
                    today = time.strftime("%Y-%m-%d")
                    if self.reminded_on != today and time.localtime().tm_hour >= 9:
                        self.reminded_on = today
                        from app.usage import subscriptions
                        await asyncio.to_thread(subscriptions.remind)
                    if backups.due(self.last_backup or self._last_backup_time()):
                        self.last_backup = time.time()
                        backups.job("create", backups.create_backup, "scheduled")
                    elif not self.tested_newest:
                        # a backup made before backups tested themselves: test it once
                        self.tested_newest = True
                        newest = next(iter(backups.list_backups()), None)
                        if newest and newest.get("present") and not newest.get("last_test") \
                                and not any(j["status"] == "running" for j in backups.JOBS.values()):
                            backups.job("restore-test", backups.restore_test, newest["name"])
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                self.status["errors"] += 1
            await asyncio.sleep(max(2.0, period))

    def _last_backup_time(self):
        items = backups.list_backups()
        if not items:
            return time.time()  # first run: wait for the next scheduled time
        from datetime import datetime
        try:
            return datetime.fromisoformat(items[0]["created"]).timestamp()
        except (KeyError, ValueError):
            return time.time()

    async def start(self):
        self.task = asyncio.create_task(self.loop(), name="monitor")

    async def stop(self):
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
        history.close()


services_values = {}
