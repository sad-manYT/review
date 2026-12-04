import argparse
import getpass
import http.client
import os
import re
import secrets
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

CHECKS = ",".join(
    [
        "not_a_server_error",
        "response_schema_conformance",
        "content_type_conformance",
        "ignored_auth",
        "missing_required_header",
        "unsupported_method",
    ]
)
IDENTITY_OPERATIONS = (
    "^(update_me_api_v1_users_me_patch|change_my_password_api_v1_users_me_password_put)$"
)
SERVER_ERROR_CODE = "ST101"
FAILURE_LINE = re.compile(r"(ST\d{3}) ([^:\n]+): (\d+)")
CASES_LINE = re.compile(r"(\d+) generated(?:, (\d+) found (\d+) unique failures)?")
HOOKS_DIR = Path(__file__).resolve().parent


def is_healthy(base_url: str) -> bool:
    parts = urlsplit(base_url)
    connection_class = (
        http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    )
    connection = connection_class(parts.hostname, parts.port, timeout=5)
    try:
        connection.request("GET", "/health")
        return connection.getresponse().status == 200
    except OSError:
        return False
    finally:
        connection.close()


def wait_for_app(base_url: str, minutes: int) -> bool:
    deadline = time.monotonic() + minutes * 60
    while time.monotonic() < deadline:
        if is_healthy(base_url):
            return True
        time.sleep(15)
    return False


def run_chunk(args: argparse.Namespace, index: int, environment: dict[str, str]) -> dict:
    seed = secrets.randbelow(2**32)
    mode = "profile" if index % 2 == 0 else "admin"
    filter_option = "--include" if mode == "profile" else "--exclude"
    environment = {**environment, "FUZZ_MODE": mode}
    log_path = Path(args.workdir) / f"chunk-{index:04d}.txt"
    command = [
        sys.executable,
        "-m",
        "schemathesis.cli",
        "run",
        f"{args.url}/openapi.json",
        "--checks",
        CHECKS,
        "--max-examples",
        str(args.max_examples),
        "--workers",
        str(args.workers),
        "--request-timeout",
        "10",
        "--seed",
        str(seed),
        f"{filter_option}-operation-id-regex",
        IDENTITY_OPERATIONS,
    ]
    started = time.monotonic()
    status = "ok"
    with log_path.open("w", encoding="utf-8") as log:
        try:
            result = subprocess.run(  # noqa: S603
                command,
                env=environment,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=args.chunk_timeout * 60,
                check=False,
            )
            exit_code = result.returncode
        except subprocess.TimeoutExpired:
            exit_code = -1
            status = "timeout"
    text = log_path.read_text(encoding="utf-8", errors="replace")
    cases = CASES_LINE.search(text)
    failures = Counter()
    for code, _, count in FAILURE_LINE.findall(text):
        failures[code] += int(count)
    return {
        "index": index,
        "mode": mode,
        "seed": seed,
        "status": status,
        "exit_code": exit_code,
        "seconds": int(time.monotonic() - started),
        "cases": int(cases.group(1)) if cases else 0,
        "failures": failures,
    }


def write_summary(path: Path, state: dict) -> None:
    elapsed = datetime.now() - state["started"]
    totals = Counter()
    for chunk in state["chunks"]:
        totals.update(chunk["failures"])
    lines = [
        f"Начало:            {state['started']:%d.%m.%Y %H:%M:%S}",
        f"Последнее обновление: {datetime.now():%d.%m.%Y %H:%M:%S}",
        f"Длительность:      {str(elapsed).split('.')[0]} (цель: {state['hours']} ч)",
        f"Завершено циклов:  {len(state['chunks'])}",
        f"Запросов отправлено: {sum(chunk['cases'] for chunk in state['chunks'])}",
        f"Ошибок сервера ({SERVER_ERROR_CODE}): {totals.get(SERVER_ERROR_CODE, 0)}",
        f"Остановок приложения: {state['app_down']}",
        f"Все замечания по кодам: {dict(totals) or 'нет'}",
        "",
        "Циклы:",
    ]
    for chunk in state["chunks"]:
        lines.append(
            f"  {chunk['index']:>4} [{chunk['mode']}]: seed={chunk['seed']} "
            f"запросов={chunk['cases']} время={chunk['seconds']}с "
            f"код={chunk['exit_code']} {chunk['status']} "
            f"замечания={dict(chunk['failures']) or '-'}"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Длительное фаззинг-тестирование API инструментом Schemathesis"
    )
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--email", default="admin@example.com")
    parser.add_argument("--hours", type=float, default=10.5)
    parser.add_argument("--max-examples", type=int, default=200)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--chunk-timeout", type=int, default=45, help="Минут на один цикл")
    parser.add_argument("--workdir", default="fuzz-work")
    args = parser.parse_args(argv)

    password = os.environ.get("FUZZ_PASSWORD") or getpass.getpass(f"Пароль {args.email}: ")
    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    environment = {
        **os.environ,
        "FUZZ_BASE_URL": args.url,
        "FUZZ_EMAIL": args.email,
        "FUZZ_PASSWORD": password,
        "SCHEMATHESIS_HOOKS": "fuzz_hooks",
        "PYTHONPATH": os.pathsep.join(filter(None, [str(HOOKS_DIR), os.environ.get("PYTHONPATH")])),
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "NO_COLOR": "1",
    }

    if not is_healthy(args.url):
        raise SystemExit(f"Приложение недоступно по адресу {args.url}/health")

    state = {"started": datetime.now(), "hours": args.hours, "chunks": [], "app_down": 0}
    deadline = state["started"] + timedelta(hours=args.hours)
    summary_path = workdir / "summary.txt"
    print(f"Фаззинг запущен, окончание не раньше {deadline:%d.%m.%Y %H:%M}. Остановка: Ctrl+C.")

    try:
        index = 0
        while datetime.now() < deadline:
            index += 1
            if not is_healthy(args.url):
                state["app_down"] += 1
                print("Приложение недоступно, ожидание восстановления до 10 минут...")
                write_summary(summary_path, state)
                if not wait_for_app(args.url, 10):
                    print("Приложение не восстановилось, фаззинг остановлен.")
                    break
            chunk = run_chunk(args, index, environment)
            state["chunks"].append(chunk)
            write_summary(summary_path, state)
            print(
                f"[{datetime.now():%H:%M:%S}] цикл {index} ({chunk['mode']}): "
                f"запросов {chunk['cases']}, замечания {dict(chunk['failures']) or 'нет'}"
            )
    except KeyboardInterrupt:
        print("Остановлено пользователем.")

    write_summary(summary_path, state)
    print(summary_path.read_text(encoding="utf-8"))
    server_errors = sum(chunk["failures"].get(SERVER_ERROR_CODE, 0) for chunk in state["chunks"])
    return 1 if server_errors else 0


if __name__ == "__main__":
    sys.exit(main())
