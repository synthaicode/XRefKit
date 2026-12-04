"""Compatibility entry point for the core Skill/Knowledge audit."""
from xrefkit.skill_knowledge_audit import audit, main

__all__ = ["audit", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
