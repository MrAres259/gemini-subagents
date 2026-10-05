"""Generate the coder agent definitions from coder.template.md.

    python agents/make_agents.py            # writes agents/<name>/agent.md for every name below

install.ps1 copies agents/<name>/ to %USERPROFILE%\\.gemini\\config\\agents\\<name>\\ so every
Antigravity session can launch them (`/agent run coder-alpha ...`) and, unlike agents created on
the fly with define_subagent, they inherit rules, AGENTS.md and hooks (inheritCustomizations: true).
"""
from pathlib import Path

NAMES = ["coder-alpha", "coder-beta", "coder-gamma", "coder-delta",
         "coder-epsilon", "coder-zeta", "coder-eta"]

HERE = Path(__file__).resolve().parent


def main() -> None:
    template = (HERE / "coder.template.md").read_text(encoding="utf-8")
    for name in NAMES:
        out = HERE / name / "agent.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(template.replace("{{NAME}}", name), encoding="utf-8")
        print(f"wrote {out.relative_to(HERE.parent)}")


if __name__ == "__main__":
    main()
