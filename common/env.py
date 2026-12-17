"""Loads this VM tree's .env file."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def load_env(path: Path = ENV_FILE) -> None:
    """Real environment variables win over the file, so the manager can override per app."""
    for key, value in parse_env_file(path).items():
        os.environ.setdefault(key, value)


def get(key: str, default: str | None = None) -> str:
    value = os.environ.get(key, default)
    if value is None:
        raise RuntimeError(f"Missing setting {key}. Add it to {ENV_FILE}.")
    return value


def get_int(key: str, default: int | None = None) -> int:
    return int(get(key, None if default is None else str(default)))


load_env()
RUNTIME_DIR = Path(os.environ.get("OBS_RUNTIME_DIR", str(ROOT / "runtime")))


def set_value(key: str, value: str, path: Path = ENV_FILE) -> None:
    """Set KEY=value in the .env file, keeping every other line as it is."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    for index, line in enumerate(lines):
        if line.split("=", 1)[0].strip() == key and not line.lstrip().startswith("#"):
            lines[index] = f"{key}={value}"
            break
    else:
        lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.environ[key] = value
