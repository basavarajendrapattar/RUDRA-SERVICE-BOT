"""Background job handlers."""


def register(plat) -> None:
    plat.job_handlers["kb.index"] = lambda tenant, p: tenant.kb.index(p["doc_id"], p["version"])
