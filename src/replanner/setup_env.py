import re
import secrets
from pathlib import Path


def create_env(example: Path, target: Path) -> str:
    if target.exists():
        return f"{target.name} already exists, left as it is"
    password = secrets.token_urlsafe(24)
    lines = []
    for line in example.read_text(encoding="utf-8").splitlines():
        if line.startswith("POSTGRES_PASSWORD="):
            line = f"POSTGRES_PASSWORD={password}"
        elif line.startswith("DATABASE_URL="):
            line = re.sub(r"//([^:]+):[^@]*@", lambda m: f"//{m.group(1)}:{password}@", line)
        lines.append(line)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return f"made {target.name} with a new database password"
