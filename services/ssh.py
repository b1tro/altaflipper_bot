import asyncio
import re
import shlex
from typing import Awaitable, Callable, Optional

import asyncssh

from ..config import settings
from . import scripts as scripts_svc

ProgressCb = Callable[..., Awaitable[None]]

def server_label(srv: dict) -> str:
    return f"{srv['user']}@{srv['host']}:{srv['port']}"

async def _connect(srv: dict) -> asyncssh.SSHClientConnection:
    return await asyncssh.connect(
        srv["host"],
        port=int(srv["port"]),
        username=srv["user"],
        password=srv["password"],
        known_hosts=None,
        connect_timeout=15,
        # Держим соединение живым, чтобы переиспользовать его в пуле и не делать
        # дорогой TLS/SSH-хендшейк на каждый tail/is_running планировщика.
        keepalive_interval=20,
        keepalive_count_max=3,
    )

# ── Пул постоянных SSH-соединений ────────────────────────────────────────────
# Раньше КАЖДЫЙ tail_log/is_running/… открывал новое соединение. При 30-40
# серверах планировщик делал десятки SSH-хендшейков каждые scheduler_tick_sec,
# а криптография хендшейка в asyncssh выполняется в общем event loop — он
# насыщался, и обработчики кнопок Telegram начинали тормозить. Теперь на хост
# держим одно живое соединение и гоняем команды по нему (отдельные каналы можно
# открывать параллельно). При обрыве — один прозрачный реконнект.
_conn_pool: dict[str, asyncssh.SSHClientConnection] = {}
_conn_locks: dict[str, asyncio.Lock] = {}


def _host_key(srv: dict) -> str:
    return f"{srv['user']}@{srv['host']}:{srv['port']}"


def _lock_for(key: str) -> asyncio.Lock:
    lk = _conn_locks.get(key)
    if lk is None:
        lk = _conn_locks[key] = asyncio.Lock()
    return lk


async def _get_pooled(srv: dict) -> asyncssh.SSHClientConnection:
    key = _host_key(srv)
    conn = _conn_pool.get(key)
    if conn is not None and not conn.is_closed():
        return conn
    async with _lock_for(key):
        conn = _conn_pool.get(key)
        if conn is not None and not conn.is_closed():
            return conn
        conn = await _connect(srv)
        _conn_pool[key] = conn
        return conn


def drop_pooled(srv: dict) -> None:
    """Закрыть и забыть пуллинг-соединение хоста (после ребута/удаления сервера
    или при ошибке)."""
    key = _host_key(srv)
    conn = _conn_pool.pop(key, None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


async def run_cmd(srv: dict, cmd: str, *, check: bool = False,
                  timeout: float | None = None):
    """Выполнить команду по переиспользуемому соединению хоста. При обрыве
    соединения — один реконнект и повтор."""
    last_exc: Exception | None = None
    for attempt in (1, 2):
        try:
            conn = await _get_pooled(srv)
            return await conn.run(cmd, check=check, timeout=timeout)
        except asyncssh.ProcessError:
            # Команда вернула ненулевой код (check=True) — соединение исправно,
            # пробрасываем сразу, без реконнекта.
            raise
        except (asyncssh.ChannelOpenError, asyncssh.ConnectionLost,
                asyncssh.DisconnectError, OSError, ConnectionError,
                asyncio.TimeoutError, BrokenPipeError) as exc:
            last_exc = exc
            drop_pooled(srv)
    raise last_exc  # type: ignore[misc]

def _venv_dir() -> str:
    return f"{settings.remote_workdir.rstrip('/')}/.venv"

def _venv_python() -> str:
    return f"{_venv_dir()}/bin/python"

def _venv_pip() -> str:
    return f"{_venv_dir()}/bin/pip"

def _pip_summary(output: str) -> str:
    m = re.search(r"Successfully installed ([^\n]+)", output or "")
    if m:
        pkgs = m.group(1).strip().split()
        if len(pkgs) <= 3:
            return f"установлено {len(pkgs)}: {', '.join(pkgs)}"
        return f"установлено {len(pkgs)} пакетов"
    if "Requirement already satisfied" in (output or "") and "Successfully" not in (output or ""):
        return "обновлений нет"
    return "ok"

async def _noop_progress(*_args, **_kwargs) -> None:
    return None

async def _upload_files(conn: asyncssh.SSHClientConnection, workdir: str) -> None:
    missing = scripts_svc.missing()
    if missing:
        raise RuntimeError(f"в кэше бота нет файлов: {', '.join(missing)}")
    async with conn.start_sftp_client() as sftp:
        for name in scripts_svc.SCRIPT_FILES:
            local = scripts_svc.file_path(name)
            remote_tmp = f"{workdir}/.{name}.upload"
            await sftp.put(str(local), remote_tmp)
    for name in scripts_svc.SCRIPT_FILES:
        remote_tmp = f"{workdir}/.{name}.upload"
        remote = f"{workdir}/{name}"
        await conn.run(
            f"mv {shlex.quote(remote_tmp)} {shlex.quote(remote)}", check=True,
        )

async def _ensure_python_build_deps(conn) -> str:
    """Доставляет пакеты для venv и сборки колёс. Свежий Debian/Ubuntu идёт без
    python3-venv → `python3 -m venv` падает с «ensurepip is not available». Имя
    venv-пакета зависит от минорной версии Python (python3.12-venv и т.п.).
    Требует passwordless sudo (как и плановый reboot). venv-пакеты ставим
    отдельным вызовом (критично), build-deps для curl_cffi — следующим (best
    effort). Возвращает хвост вывода для диагностики."""
    rv = await conn.run(
        "python3 -c 'import sys;print(\"%d.%d\" % sys.version_info[:2])'", check=False)
    ver = (rv.stdout or "").strip()
    venv_pkg = f"python{ver}-venv" if re.fullmatch(r"\d+\.\d+", ver) else ""
    apt = "sudo DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=300"
    cmd = (
        f"{apt} update -y 2>&1 | tail -n 2; "
        f"{apt} install -y python3-venv {venv_pkg} python3-pip 2>&1 | tail -n 15; "
        f"{apt} install -y python3-dev build-essential libffi-dev 2>&1 | tail -n 5"
    )
    r = await conn.run(cmd, check=False)
    return ((r.stdout or "") + (r.stderr or "")).strip()[-400:]


async def provision_server(
    srv: dict,
    recreate_venv: bool = True,
    progress: Optional[ProgressCb] = None,
    pip_timeout: int = 600,
) -> None:
    progress = progress or _noop_progress
    workdir = settings.remote_workdir.rstrip("/")
    log_dir = settings.remote_log_dir.rstrip("/")
    venv_dir = _venv_dir()
    venv_python = _venv_python()
    venv_pip = _venv_pip()

    await progress("ssh", "start")
    try:
        conn = await _connect(srv)
    except Exception as exc:
        await progress("ssh", "fail", str(exc))
        raise
    await progress("ssh", "ok")

    async with conn:
        # Fail-fast: без файлов в кэше бота заливка всё равно упадёт (_upload_files),
        # но уже ПОСЛЕ создания venv — admin видел загадочный FAIL. Проверяем сразу.
        missing = scripts_svc.missing()
        if missing:
            detail = (f"в кэше бота нет файлов: {', '.join(missing)} — "
                      f"загрузите их в «📦 Скрипты»")
            await progress("files", "fail", detail)
            raise RuntimeError(detail)

        await progress("mkdir", "start")
        await conn.run(
            f"mkdir -p {shlex.quote(workdir)} {shlex.quote(log_dir)}",
            check=True,
        )
        await progress("mkdir", "ok")

        await progress("venv", "start")
        if recreate_venv:
            await conn.run(f"rm -rf {shlex.quote(venv_dir)}", check=False)
        check = await conn.run(f"test -x {shlex.quote(venv_python)}", check=False)
        if check.exit_status != 0:
            r = await conn.run(
                f"python3 -m venv {shlex.quote(venv_dir)} 2>&1",
                check=False,
            )
            if r.exit_status != 0:
                # Свежий Debian/Ubuntu без python3-venv → доставляем пакеты
                # (и build-deps для curl_cffi) и пробуем создать venv ещё раз.
                await progress("venv", "start", "нет python3-venv — доставляю пакеты...")
                apt_tail = await _ensure_python_build_deps(conn)
                await conn.run(f"rm -rf {shlex.quote(venv_dir)}", check=False)
                r = await conn.run(
                    f"python3 -m venv {shlex.quote(venv_dir)} 2>&1",
                    check=False,
                )
                if r.exit_status != 0:
                    detail = ((r.stdout or "") + (r.stderr or "")).strip()[-300:]
                    await progress("venv", "fail",
                                   f"{detail or 'python3 -m venv failed'} | apt: {apt_tail}")
                    raise RuntimeError("venv creation failed")
        await progress("venv", "ok")

        await progress("files", "start")
        try:
            await _upload_files(conn, workdir)
        except Exception as exc:
            await progress("files", "fail", str(exc))
            raise
        await progress("files", "ok")

        await progress("pip", "start")
        req = f"{workdir}/requirements.txt"
        pip_cmd = (
            f"{shlex.quote(venv_pip)} install --upgrade pip 2>&1 | tail -n 3; "
            f"{shlex.quote(venv_pip)} install -r {shlex.quote(req)} 2>&1"
        )

        async def _run_pip():
            return await asyncio.wait_for(conn.run(pip_cmd, check=False), timeout=pip_timeout)

        try:
            r = await _run_pip()
        except asyncio.TimeoutError:
            await progress("pip", "fail", f"timeout {pip_timeout} сек")
            raise RuntimeError("pip install timeout")
        if r.exit_status != 0:
            # Частая причина — сборка curl_cffi без build-deps (gcc/libffi). venv мог
            # создаться штатно, поэтому build-deps ещё не ставились — доставляем и
            # повторяем pip один раз.
            await progress("pip", "start", "ставлю build-deps (gcc/libffi) и повторяю pip...")
            apt_tail = await _ensure_python_build_deps(conn)
            try:
                r = await _run_pip()
            except asyncio.TimeoutError:
                await progress("pip", "fail", f"timeout {pip_timeout} сек | apt: {apt_tail}")
                raise RuntimeError("pip install timeout")
            if r.exit_status != 0:
                tail = ((r.stdout or "") + (r.stderr or "")).strip()[-400:]
                await progress("pip", "fail", f"{tail or 'non-zero exit'} | apt: {apt_tail}")
                raise RuntimeError("pip install failed")
        await progress("pip", "ok", _pip_summary(r.stdout or ""))

        await progress("verify", "start")
        chk = await conn.run(
            f"{shlex.quote(venv_python)} -c "
            f"{shlex.quote('import requests, websocket, curl_cffi')} 2>&1",
            check=False,
        )
        if chk.exit_status != 0:
            detail = ((chk.stdout or "") + (chk.stderr or "")).strip()[-300:]
            await progress("verify", "fail", detail or "import error")
            raise RuntimeError("imports failed")
        await progress("verify", "ok")

async def sync_files(
    srv: dict,
    run_pip: bool = True,
    progress: Optional[ProgressCb] = None,
    pip_timeout: int = 600,
) -> None:
    progress = progress or _noop_progress
    workdir = settings.remote_workdir.rstrip("/")
    venv_python = _venv_python()
    venv_pip = _venv_pip()

    await progress("ssh", "start")
    try:
        conn = await _connect(srv)
    except Exception as exc:
        await progress("ssh", "fail", str(exc))
        raise
    await progress("ssh", "ok")

    async with conn:
        if run_pip:
            chk = await conn.run(f"test -x {shlex.quote(venv_python)}", check=False)
            if chk.exit_status != 0:
                await progress("venv", "fail", ".venv отсутствует — сделайте «Полную установку»")
                raise RuntimeError("venv missing")

        await conn.run(f"mkdir -p {shlex.quote(workdir)}", check=True)

        await progress("files", "start")
        try:
            await _upload_files(conn, workdir)
        except Exception as exc:
            await progress("files", "fail", str(exc))
            raise
        await progress("files", "ok")

        if not run_pip:
            return

        await progress("pip", "start")
        req = f"{workdir}/requirements.txt"
        try:
            r = await asyncio.wait_for(
                conn.run(
                    f"{shlex.quote(venv_pip)} install -r {shlex.quote(req)} 2>&1",
                    check=False,
                ),
                timeout=pip_timeout,
            )
        except asyncio.TimeoutError:
            await progress("pip", "fail", f"timeout {pip_timeout} сек")
            raise RuntimeError("pip install timeout")
        if r.exit_status != 0:
            tail = ((r.stdout or "") + (r.stderr or "")).strip()[-500:]
            await progress("pip", "fail", tail or "non-zero exit")
            raise RuntimeError("pip install failed")
        await progress("pip", "ok", _pip_summary(r.stdout or ""))

async def upload_config(srv: dict, local_config: str, remote_name: str) -> str:
    config_dir = settings.remote_config_dir.rstrip("/")
    remote_path = f"{config_dir}/{remote_name}"
    async with await _connect(srv) as conn:
        await conn.run(f"mkdir -p {shlex.quote(config_dir)}", check=True)
        async with conn.start_sftp_client() as sftp:
            await sftp.put(local_config, remote_path)
    return remote_path

async def overwrite_config(srv: dict, content: str, remote_name: str) -> str:
                                                                   
    config_dir = settings.remote_config_dir.rstrip("/")
    remote_path = f"{config_dir}/{remote_name}"
    tmp_path = remote_path + ".tmp"
    async with await _connect(srv) as conn:
        await conn.run(f"mkdir -p {shlex.quote(config_dir)}", check=True)
        async with conn.start_sftp_client() as sftp:
            async with sftp.open(tmp_path, "w") as f:
                await f.write(content)
        await conn.run(f"mv {shlex.quote(tmp_path)} {shlex.quote(remote_path)}", check=True)
    return remote_path

async def start_script(srv: dict, remote_config_path: str, log_name: str) -> tuple[int, str]:
    workdir = settings.remote_workdir
    log_dir = settings.remote_log_dir.rstrip("/")
    log_path = f"{log_dir}/{log_name}"
    python_bin = settings.python_bin
    script_path = settings.script_path

    startup = (
        f"cd {shlex.quote(workdir)} && "
        f"exec {shlex.quote(python_bin)} {shlex.quote(script_path)} {shlex.quote(remote_config_path)}"
    )
    pid_file = f"{log_path}.pid"

    cmd = (
        f"mkdir -p {shlex.quote(log_dir)} && "
        f": > {shlex.quote(log_path)} && "
        f"( nohup sh -lc {shlex.quote(startup)} "
        f">> {shlex.quote(log_path)} 2>&1 < /dev/null & "
        f"echo $! > {shlex.quote(pid_file)} ) </dev/null >/dev/null 2>&1 && "
        f"sleep 0.2 && cat {shlex.quote(pid_file)}"
    )
    result = await run_cmd(srv, cmd, check=True, timeout=15)
    try:
        pid = int((result.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        pid = 0
    return pid, log_path

async def truncate_log(srv: dict, log_path: str) -> None:
                                       
    if not log_path:
        return
    await run_cmd(srv, f": > {shlex.quote(log_path)}", check=False)

async def is_running(srv: dict, pid: int) -> bool:
    result = await run_cmd(srv, f"kill -0 {int(pid)} >/dev/null 2>&1; echo $?", check=True)
    return result.stdout.strip().endswith("0")

async def write_kill_marker(srv: dict, log_paths, reason: str) -> None:
    """Дописывает причину остановки в лог(и) скрипта ПЕРЕД kill.

    Маркер `══ KILL by bot: <reason> ══` остаётся в хвосте лога, и монитор
    подставляет эту причину в финализацию вместо общего «script exited».
    Так у любой остановки, инициированной ботом, всегда есть явная причина."""
    if not reason or not log_paths:
        return
    if isinstance(log_paths, str):
        log_paths = [log_paths]
    line = f"  ══ KILL by bot: {reason} ══"
    for lp in log_paths:
        if not lp:
            continue
        try:
            await run_cmd(
                srv,
                f"printf '%s\\n' {shlex.quote(line)} >> {shlex.quote(lp)}",
                check=False,
            )
        except Exception:
            pass

async def stop_process(srv: dict, pid: int, *, reason: str = "",
                       log_path: str = "") -> None:
    await write_kill_marker(srv, log_path, reason)
    await run_cmd(
        srv,
        f"kill -TERM {int(pid)} >/dev/null 2>&1; "
        f"for i in $(seq 1 35); do kill -0 {int(pid)} >/dev/null 2>&1 || exit 0; sleep 1; done; "
        f"kill -KILL {int(pid)} >/dev/null 2>&1; "
        f"true",
        check=False,
    )

async def kill_all_scripts(srv: dict, *, reason: str = "", log_paths=()) -> None:
    await write_kill_marker(srv, log_paths, reason)
    script = shlex.quote(settings.script_path)
    cmd = (
        f"pkill -TERM -f {script} >/dev/null 2>&1; "
        f"for i in $(seq 1 35); do pgrep -f {script} >/dev/null 2>&1 || break; sleep 1; done; "
        f"pkill -KILL -f {script} >/dev/null 2>&1; "
        f"true"
    )
    await run_cmd(srv, cmd, check=False)

async def reboot(srv: dict) -> None:
    try:
        async with await _connect(srv) as conn:
            await conn.run("nohup sh -c 'sleep 1; sudo reboot' >/dev/null 2>&1 &", check=False)
    except Exception:
        pass
    finally:
        # Сервер уходит в ребут — пуллинг-соединение станет мёртвым, выкидываем.
        drop_pooled(srv)

async def ping(srv: dict, timeout: int = 5) -> bool:
                                                                               
    try:
        conn = await asyncio.wait_for(_connect(srv), timeout=timeout)
        try:
            r = await conn.run("echo ok", check=False)
        finally:
            conn.close()
        return (r.stdout or "").strip() == "ok"
    except Exception:
        return False

async def wait_until_up(srv: dict, max_wait_sec: int = 120, poll_sec: int = 3) -> bool:
                                                                 
    deadline = asyncio.get_event_loop().time() + max_wait_sec
                                                                 
    await asyncio.sleep(5)
    while asyncio.get_event_loop().time() < deadline:
        if await ping(srv, timeout=4):
            return True
        await asyncio.sleep(poll_sec)
    return False

async def tail_log(srv: dict, log_path: str, lines: int | None = None, max_chars: int = 8000) -> str:
    if not log_path:
        return ""
    n = int(lines or settings.log_tail_lines)
    cmd = f"tail -n {n} {shlex.quote(log_path)} 2>&1 || true"
    result = await run_cmd(srv, cmd, check=False)
    text = (result.stdout or "").strip()
    if len(text) > max_chars:
        text = text[-max_chars:]
    return text

async def latest_log_path(srv: dict) -> str:
                                                                                    
    log_dir = settings.remote_log_dir.rstrip("/")
    cmd = (
        f"ls -1t {shlex.quote(log_dir)}/*.log 2>/dev/null | head -n 1 || true"
    )
    try:
        r = await run_cmd(srv, cmd, check=False)
        return (r.stdout or "").strip().splitlines()[0] if (r.stdout or "").strip() else ""
    except Exception:
        return ""

async def log_mtime(srv: dict, log_path: str) -> float:
                                                              
    cmd = f"stat -c %Y {shlex.quote(log_path)} 2>/dev/null || echo 0"
    async with await _connect(srv) as conn:
        result = await conn.run(cmd, check=False)
    try:
        return float((result.stdout or "0").strip())
    except Exception:
        return 0.0

def _remote_script_path() -> str:
    script_path = settings.script_path
    if script_path.startswith("/"):
        return script_path
    return f"{settings.remote_workdir.rstrip('/')}/{script_path}"

async def validate(srv: dict) -> dict:
    checks: list[tuple[str, bool, str]] = []
    workdir = settings.remote_workdir.rstrip("/")
    venv_dir = f"{workdir}/.venv"
    venv_python = f"{venv_dir}/bin/python"
    script_path = _remote_script_path()
    ws_path = f"{workdir}/mexc_private_ws.py"
    req_path = f"{workdir}/requirements.txt"
    try:
        async with await _connect(srv) as conn:
            checks.append(("ssh", True, "ok"))
            for label, cmd in (
                ("workdir", f"test -d {shlex.quote(workdir)}"),
                ("script", f"test -f {shlex.quote(script_path)}"),
                ("ws", f"test -f {shlex.quote(ws_path)}"),
                ("requirements", f"test -f {shlex.quote(req_path)}"),
                ("venv", f"test -d {shlex.quote(venv_dir)}"),
                ("venv_python", f"test -x {shlex.quote(venv_python)}"),
                (
                    "imports",
                    f"{shlex.quote(venv_python)} -c "
                    f"{shlex.quote('import requests, websocket, curl_cffi')}",
                ),
            ):
                r = await conn.run(cmd, check=False)
                checks.append((label, r.exit_status == 0, ""))
    except Exception as exc:
        checks.append(("ssh", False, str(exc)))
    ok = all(c[1] for c in checks)
    failed = [label for label, passed, _ in checks if not passed]
    status = "OK" if ok else f"FAIL: {', '.join(failed)}"
    return {"ok": ok, "status": status, "checks": checks}
