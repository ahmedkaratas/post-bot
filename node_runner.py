"""Botun tweet taraması ve görsel üretimi için ortak Node süreç sınırı."""
import errno
import logging
import os
from pathlib import Path
import signal
import subprocess
import threading
import time

_slot = threading.BoundedSemaphore(1)
_RESOURCE_ERRORS = ("pthread_create", "resource temporarily unavailable", "uv_thread_create",
                    "can't start new thread", "spawn eagain")


class NodeCapacityError(RuntimeError):
    pass


def resource_summary():
    """Konteynerde görünür olan cgroup v2 sayaçlarını göster."""
    root = Path("/sys/fs/cgroup")
    try:
        for line in Path("/proc/self/cgroup").read_text().splitlines():
            if line.startswith("0::/") and ".." not in line:
                candidate = root / line[4:]
                if (candidate / "pids.current").exists():
                    root = candidate
    except OSError:
        pass

    def read(name):
        try:
            return (root / name).read_text().strip()
        except OSError:
            return "?"

    def mib(name):
        value = read(name)
        return f"{int(value) // (1024 * 1024)} MiB" if value.isdecimal() else value

    return (f"PID {read('pids.current')}/{read('pids.max')} • "
            f"RAM {mib('memory.current')}/{mib('memory.max')}")


def _execute(command, *, timeout, cwd, env):
    # Önce Puppeteer'a ayrı Chromium süreç grubunu kapatma fırsatı ver.
    with subprocess.Popen(command, cwd=cwd, env=env, text=True, encoding="utf-8",
                          errors="replace", stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          start_new_session=(os.name == "posix")) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
        except BaseException:
            for sig in (signal.SIGTERM, signal.SIGINT):
                if proc.poll() is not None:
                    break
                proc.send_signal(sig)
                try:
                    proc.communicate(timeout=3)
                    break
                except subprocess.TimeoutExpired:
                    pass
            if proc.poll() is None:
                if os.name == "posix":
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    proc.kill()
                proc.wait()
            raise
        return subprocess.CompletedProcess(command, proc.returncode, out, err)


def run_node(args, *, timeout, cwd=None, extra_env=None, queue_timeout=110, deadline=None):
    """Bir defada bir iş. Yalnızca geçici kaynak yetersizliğinde bir kez tekrarla.

    deadline (time.monotonic tabanlı) verilirse kuyrukta bekleyen süre de
    toplam süre bütçesinden düşülür.
    """
    wait = queue_timeout
    if deadline is not None:
        wait = min(wait, max(0.1, deadline - time.monotonic()))
    if not _slot.acquire(timeout=wait):
        raise RuntimeError("Tarayıcı meşgul. Biraz sonra tekrar deneyin.")
    try:
        env = os.environ.copy()
        env.setdefault("UV_THREADPOOL_SIZE", "2")
        env.update(extra_env or {})
        command = ["node", "--v8-pool-size=1", *args]
        for attempt in range(2):
            run_timeout = timeout if deadline is None else max(0.1, deadline - time.monotonic())
            try:
                result = _execute(command, timeout=run_timeout, cwd=cwd, env=env)
                if result.returncode == 0 or not any(
                    msg in result.stderr.lower() for msg in _RESOURCE_ERRORS
                ):
                    return result
            except OSError as exc:
                if exc.errno not in (errno.EAGAIN, errno.ENOMEM):
                    raise
            logging.warning("Node kaynak sınırı, deneme %d/2 • %s", attempt + 1, resource_summary())
            if not attempt:
                time.sleep(2)
        raise NodeCapacityError("Node için işlem veya bellek kapasitesi yetersiz. "
                                "Sunucuda PID ve RAM sınırlarını kontrol edin.")
    finally:
        _slot.release()
