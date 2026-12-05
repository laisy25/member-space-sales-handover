"""生成 evidence/ 下的三份实跑记录（UTF-8、LF）：

    python scripts/make_evidence.py

1. tests.txt      —— `python -m pytest` 全量输出（默认连本机 PostgreSQL 16 测试库）
2. migration.txt  —— 在全新库上 alembic upgrade / downgrade / 再 upgrade，并列出表
3. smoke.txt      —— 真起 uvicorn + 真打 HTTP 的端到端冒烟（CRM 走桩）
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence"
PY = sys.executable

PG_HOST, PG_PORT, PG_USER = "127.0.0.1", 5547, "postgres"
TEST_DB = "handover2496"
MIG_DB = "handover2496_evidence"
def url(db: str) -> str:
    return f"postgresql+psycopg://{PG_USER}@{PG_HOST}:{PG_PORT}/{db}"


def run(args: list[str], *, env: dict[str, str], cwd: Path = ROOT) -> tuple[int, str]:
    merged = {**os.environ, **env, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    proc = subprocess.run(args, cwd=cwd, env=merged, capture_output=True, text=True, encoding="utf-8")
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def header(title: str, command: str) -> str:
    stamp = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S%z")
    return (
        f"# {title}\n"
        f"# 机器：Windows / Python {sys.version.split()[0]} / PostgreSQL 16.9 (127.0.0.1:{PG_PORT})\n"
        f"# 时间：{stamp} (Asia/Shanghai)\n"
        f"# 命令：{command}\n"
        f"# 工作目录：{ROOT}\n"
        + "-" * 78 + "\n"
    )


def write(name: str, body: str) -> None:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    (EVIDENCE / name).write_bytes(body.replace("\r\n", "\n").encode("utf-8"))
    print(f"写出 evidence/{name}（{len(body)} 字符）")


def psycopg_connect(db: str):
    import psycopg

    return psycopg.connect(host=PG_HOST, port=PG_PORT, user=PG_USER, dbname=db, autocommit=True)


def recreate_db(name: str) -> None:
    with psycopg_connect("postgres") as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}"')
        conn.execute(f'CREATE DATABASE "{name}"')


def table_list(db: str) -> list[str]:
    with psycopg_connect(db) as conn:
        rows = conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema='public' ORDER BY table_name"
        ).fetchall()
    return [r[0] for r in rows]


def evidence_tests() -> None:
    env = {"HANDOVER_TEST_DATABASE_URL": url(TEST_DB)}
    code, out = run([PY, "-m", "pytest"], env=env)
    body = header("交接单服务 · 全量测试", "python -m pytest") + out
    body += f"\n[exit code: {code}]\n"
    write("tests.txt", body)


def evidence_migration() -> None:
    recreate_db(MIG_DB)
    lines = [header("Alembic 迁移在全新库上的 upgrade / downgrade / upgrade", f"python -m alembic upgrade head（库 {MIG_DB}）")]
    env = {"HANDOVER_DATABASE_URL": url(MIG_DB)}

    code, out = run([PY, "-m", "alembic", "upgrade", "head"], env=env)
    lines.append("$ python -m alembic upgrade head\n" + out + f"[exit code: {code}]\n")
    lines.append("$ 迁移后 public schema 表：" + ", ".join(table_list(MIG_DB)) + "\n")

    code, out = run([PY, "-m", "alembic", "current"], env=env)
    lines.append("$ python -m alembic current\n" + out + f"[exit code: {code}]\n")

    code, out = run([PY, "-m", "alembic", "downgrade", "base"], env=env)
    remaining = [t for t in table_list(MIG_DB) if t != "alembic_version"]
    lines.append("$ python -m alembic downgrade base\n" + out + f"[exit code: {code}]\n")
    lines.append(f"$ 回滚后业务表：{remaining if remaining else '（空）'}\n")

    code, out = run([PY, "-m", "alembic", "upgrade", "head"], env=env)
    lines.append("$ python -m alembic upgrade head（再次）\n" + out + f"[exit code: {code}]\n")
    lines.append("$ 再次迁移后 public schema 表：" + ", ".join(table_list(MIG_DB)) + "\n")

    with psycopg_connect(MIG_DB) as conn:
        indexes = conn.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname='public' "
            "AND indexname LIKE 'ix_%' ORDER BY indexname"
        ).fetchall()
        cons = conn.execute(
            "SELECT conname FROM pg_constraint WHERE conname LIKE 'uq_%' ORDER BY conname"
        ).fetchall()
    lines.append("$ 自建索引：" + ", ".join(r[0] for r in indexes) + "\n")
    lines.append("$ 唯一约束：" + ", ".join(r[0] for r in cons) + "\n")

    write("migration.txt", "".join(lines))


def wait_port(port: int, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def get(base: str, path: str):
    req = urllib.request.Request(base + path)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:  # noqa: S310 - 仅回环地址
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def evidence_smoke() -> None:
    env = {
        **os.environ,
        "HANDOVER_DATABASE_URL": url(MIG_DB),
        "OUTBOX_DRAIN_TOKEN": "smoke-token",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
    }
    port = 8085
    server = subprocess.Popen(
        [PY, "-m", "uvicorn", "handover.main:app", "--host", "127.0.0.1", "--port", str(port),
         "--log-level", "info"],
        cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
    )
    lines = [header("端到端冒烟：真起 uvicorn + 真打 HTTP + outbox 同步", f"uvicorn handover.main:app --port {port}")]
    try:
        if not wait_port(port):
            lines.append("❌ uvicorn 30s 内未监听端口\n")
            return
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                status, body = get(f"http://127.0.0.1:{port}", "/healthz")
                if status == 200:
                    lines.append(f"$ curl /healthz → {status} {body.strip()}\n")
                    break
            except OSError:
                pass
            time.sleep(0.5)
        code, out = run(
            [PY, "scripts/smoke.py", "--base", f"http://127.0.0.1:{port}", "--token", "smoke-token",
             "--database-url", url(MIG_DB)],
            env={"HANDOVER_DATABASE_URL": url(MIG_DB)},
        )
        lines.append("$ python scripts/smoke.py\n" + out + f"[exit code: {code}]\n")
    finally:
        server.terminate()
        try:
            server_out = server.communicate(timeout=15)[0] or ""
        except subprocess.TimeoutExpired:  # pragma: no cover
            server.kill()
            server_out = ""
        lines.append("$ uvicorn 服务端日志：\n" + server_out)
    write("smoke.txt", "".join(lines))


def main() -> int:
    evidence_tests()
    evidence_migration()
    evidence_smoke()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
