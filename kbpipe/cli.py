"""Command line interface.  Tokens are read from --token or the KB_TOKEN environment variable."""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
from pathlib import Path

from .config import Config
from .monitor import webhook_sink
from .pipeline import Pipeline
from .samples import write_samples
from .security import AuthError, SensitiveDataMasker


class MaskingFilter(logging.Filter):
    """Ensures no sensitive data reaches log files, whatever a module logs."""
    _masker = SensitiveDataMasker()

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self._masker(record.getMessage())
        record.args = ()
        return True


def setup_logging(level: str = "INFO", json_logs: bool = False) -> None:
    handler = logging.StreamHandler(sys.stderr)
    fmt = ('{"ts":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}'
           if json_logs else "%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    handler.setFormatter(logging.Formatter(fmt))
    handler.addFilter(MaskingFilter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)


def _pipeline(args) -> Pipeline:
    cfg = Config.load(args.config)
    sinks = [webhook_sink(os.environ["KB_ALERT_WEBHOOK"])] if os.environ.get("KB_ALERT_WEBHOOK") else []
    return Pipeline(cfg, alert_sinks=sinks)


def _token(args) -> str | None:
    return getattr(args, "token", None) or os.environ.get("KB_TOKEN")


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, default=str))


def cmd_init(args) -> int:
    d = Path(args.dir)
    d.mkdir(parents=True, exist_ok=True)
    cfg_path = d / "config.json"
    if cfg_path.exists() and not args.force:
        print(f"{cfg_path} already exists (use --force)", file=sys.stderr)
        return 1
    cfg = Config(base_dir=str(d.resolve()))
    cfg.save(cfg_path)
    if args.samples:
        write_samples(cfg.source_path, cfg.eval_path)
    p = Pipeline(Config.load(cfg_path))
    if p.access.has_users():
        print("users already exist; not creating a new admin")
        return 0
    token = p.access.create_user("admin", "admin")
    print(f"initialised {d}\nadmin token (shown once, store it in a secret manager):\n{token}")
    return 0


def cmd_user_add(args) -> int:
    p = _pipeline(args)
    p.access.authorize(_token(args), "kb:admin", "cli", "users")
    print(p.access.create_user(args.name, args.role))
    return 0


def cmd_user_revoke(args) -> int:
    p = _pipeline(args)
    p.access.authorize(_token(args), "kb:admin", "cli", "users")
    p.access.revoke_user(args.name)
    return 0


def cmd_tick(args) -> int:
    p = _pipeline(args)
    p.tick()
    for e in p.events:
        print(e)
    return 0


def cmd_run(args) -> int:  # pragma: no cover - long running
    p = _pipeline(args)
    stopping = {"flag": False}

    def stop(*_):
        stopping["flag"] = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    logging.getLogger("kbpipe").info("scheduler started: daily %s %s, window %s-%s",
                                     p.cfg.schedule_time, p.cfg.timezone,
                                     p.cfg.maintenance_window_start, p.cfg.maintenance_window_end)
    p.run_forever(stop=lambda: stopping["flag"])
    return 0


def cmd_update(args) -> int:
    p = _pipeline(args)
    jid = p.trigger_update(_token(args))
    p.tick()
    print(f"job {jid} queued; activation happens in the next maintenance window")
    for e in p.events:
        print(e)
    return 0


def cmd_rollback(args) -> int:
    p = _pipeline(args)
    v = p.rollback(_token(args), args.to, reason=args.reason)
    print(f"active version is now v{v}")
    return 0


def cmd_status(args) -> int:
    _print(_pipeline(args).status(_token(args)))
    return 0


def cmd_metrics(args) -> int:
    p = _pipeline(args)
    p.access.authorize(_token(args), "metrics:read", "cli", "metrics")
    if args.format == "prom":
        print(p.monitor.prometheus(p.store.active_version()), end="")
    else:
        _print(p.monitor.summary(source="traffic"))
    return 0


def cmd_ask(args) -> int:
    _print(_pipeline(args).ask(_token(args), args.question, client_id="cli"))
    return 0


def cmd_rag_ingest(args) -> int:
    _print(_pipeline(args).assistant.ingest_directory(_token(args), args.directory, client_id="cli"))
    return 0


def cmd_rag_ask(args) -> int:
    _print(_pipeline(args).assistant.ask(_token(args), args.question, requester_level=args.level, region=args.region,
                                         product=args.product, as_of=args.as_of, client_id="cli", debug=args.debug))
    return 0


def cmd_rag_docs(args) -> int:
    _print(_pipeline(args).assistant.list_documents(_token(args), client_id="cli"))
    return 0


def cmd_rag_withdraw(args) -> int:
    _print({"withdrawn": _pipeline(args).assistant.withdraw(_token(args), args.doc_id, args.version, client_id="cli")})
    return 0


def cmd_sent_message(args) -> int:
    _print(_pipeline(args).sentiment.handle_message(_token(args), args.conversation, args.customer, args.text,
                                                    base_reply=args.reply, client_id="cli"))
    return 0


def cmd_sent_queue(args) -> int:
    _print(_pipeline(args).sentiment.escalations(_token(args), queue=args.queue, status=args.status, client_id="cli"))
    return 0


def cmd_sent_ack(args) -> int:
    svc = _pipeline(args).sentiment
    _print(svc.resolve_escalation(_token(args), args.id, args.note or "", client_id="cli") if args.resolve
           else svc.acknowledge(_token(args), args.id, client_id="cli"))
    return 0


def cmd_sent_settings(args) -> int:
    svc = _pipeline(args).sentiment
    _print(svc.update_settings(_token(args), json.loads(args.patch), args.reason or "", client_id="cli") if args.patch
           else {"version": svc.settings_version(), "settings": svc.settings()})
    return 0


def cmd_chat(args) -> int:
    _print(_pipeline(args).chat.message(_token(args), args.customer, args.text, channel=args.channel, session_id=args.session,
                                        client_id="cli"))
    return 0


def cmd_chat_sessions(args) -> int:
    svc = _pipeline(args).chat
    _print(svc.session(_token(args), args.id, client_id="cli") if args.id else svc.sessions(_token(args), args.customer, args.status, client_id="cli"))
    return 0


def cmd_chat_settings(args) -> int:
    svc = _pipeline(args).chat
    _print(svc.update_settings(_token(args), json.loads(args.patch), args.reason or "", client_id="cli") if args.patch
           else {"version": svc.settings_version(), "settings": svc.settings()})
    return 0


def cmd_serve(args) -> int:
    from .api.app import serve
    serve(_pipeline(args), args.host, args.port)
    return 0


def cmd_org_create(args) -> int:
    import getpass
    pw = os.environ.get("KB_OWNER_PASSWORD") or getpass.getpass("owner password: ")
    _print(_pipeline(args).saas.create_org(args.name, args.slug, args.email, pw))
    return 0


def cmd_seed_demo(args) -> int:
    from .saas.demo import seed
    _print(seed(_pipeline(args), args.slug))
    return 0


def cmd_simulate(args) -> int:
    media = [n for n in args.scenario if n.startswith("media-")]
    tick = [n for n in args.scenario if n.startswith("ticket-")]
    rag = [n for n in args.scenario if n.startswith("rag-")]
    sent = [n for n in args.scenario if n.startswith("sent-")]
    chat = [n for n in args.scenario if n.startswith("chat-")]
    kb = [n for n in args.scenario if not n.startswith(("media-", "ticket-", "rag-", "sent-", "chat-"))]
    if chat or not args.scenario:
        from .chat.simulate import main as cmain
        cmain(chat)
    if sent or not args.scenario:
        from .sentiment.simulate import main as smain
        smain(sent)
    if rag or not args.scenario:
        from .rag.simulate import main as rmain
        rmain(rag)
    if tick or not args.scenario:
        from .tickets.simulate import main as tmain
        tmain(tick)
    if media or not args.scenario:
        from .media.simulate import main as mmain
        mmain(media)
    if kb or not args.scenario:
        from .simulate import main
        main(kb)
    return 0


def cmd_analyze(args) -> int:
    from .media.service import UploadedFile
    files = [UploadedFile(Path(f).read_bytes(), Path(f).name, None) for f in args.files]
    _print(_pipeline(args).media.submit(_token(args), args.customer, args.message or "", files,
                                        case_id=args.case, client_id="cli"))
    return 0


def cmd_ticket_create(args) -> int:
    import json as _json
    conv = _json.loads(Path(args.conversation).read_text())
    prof = _json.loads(args.profile) if args.profile else None
    _print(_pipeline(args).tickets.create_from_conversation(_token(args), args.customer, conv,
                                                            conversation_id=args.conversation_id, profile=prof,
                                                            case_id=args.case, client_id="cli"))
    return 0


def cmd_ticket_show(args) -> int:
    t = _pipeline(args).tickets
    _print(t.handoff_summary(_token(args), args.ticket_id, "cli") if args.summary
           else t.get_ticket(_token(args), args.ticket_id, client_id="cli"))
    return 0


def cmd_ticket_list(args) -> int:
    _print(_pipeline(args).tickets.list_tickets(_token(args), status=args.status, team=args.team, agent=args.agent,
                                                client_id="cli"))
    return 0


def cmd_ticket_settings(args) -> int:
    import json as _json
    t = _pipeline(args).tickets
    if args.patch:
        _print(t.update_settings(_token(args), _json.loads(args.patch), args.reason or "cli",
                                 apply_to_open=not args.new_tickets_only, client_id="cli"))
    else:
        _print(t.get_settings(_token(args), "cli"))
    return 0


def cmd_ticket_agent(args) -> int:
    t = _pipeline(args).tickets
    if args.status and not args.team:
        _print(t.set_agent_status(_token(args), args.agent_id, args.status, "cli"))
    else:
        _print(t.upsert_agent(_token(args), args.agent_id, args.name or args.agent_id, args.team,
                              [x for x in (args.skills or "general").split(",") if x], capacity=args.capacity,
                              status=args.status or "available", client_id="cli"))
    return 0


def cmd_media_purge(args) -> int:
    _print({"deleted": len(_pipeline(args).vault.purge_expired())})
    return 0


def cmd_media_status(args) -> int:
    p = _pipeline(args)
    _print({"cases": p.store.query("SELECT status, COUNT(*) n FROM media_cases GROUP BY status"),
            "jobs": p.store.query("SELECT status, COUNT(*) n FROM media_jobs GROUP BY status"),
            "stored_files": p.store.query("SELECT COUNT(*) n FROM media_uploads WHERE deleted_at IS NULL")})
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="kbpipe", description="Chatbot knowledge-base update pipeline")
    ap.add_argument("-c", "--config", default=os.environ.get("KB_CONFIG", "config.json"))
    ap.add_argument("--log-level", default="INFO")
    ap.add_argument("--json-logs", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create config, state and an admin token")
    s.add_argument("dir")
    s.add_argument("--samples", action="store_true", help="write sample documents and eval set")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("user-add", help="create a user token (admin)")
    s.add_argument("name")
    s.add_argument("role", choices=["admin", "operator", "auditor", "agent"])
    s.add_argument("--token")
    s.set_defaults(fn=cmd_user_add)
    s = sub.add_parser("user-revoke", help="revoke a user (admin)")
    s.add_argument("name")
    s.add_argument("--token")
    s.set_defaults(fn=cmd_user_revoke)

    sub.add_parser("tick", help="run one scheduler step now").set_defaults(fn=cmd_tick)
    sub.add_parser("run", help="run the scheduler daemon").set_defaults(fn=cmd_run)

    s = sub.add_parser("update", help="request an update now (activates in the next window)")
    s.add_argument("--token")
    s.set_defaults(fn=cmd_update)

    s = sub.add_parser("rollback", help="roll back to the previous or a given version")
    s.add_argument("--to", type=int)
    s.add_argument("--reason", default="manual")
    s.add_argument("--token")
    s.set_defaults(fn=cmd_rollback)

    for name, fn in (("status", cmd_status),):
        s = sub.add_parser(name)
        s.add_argument("--token")
        s.set_defaults(fn=fn)

    s = sub.add_parser("metrics")
    s.add_argument("--format", choices=["json", "prom"], default="json")
    s.add_argument("--token")
    s.set_defaults(fn=cmd_metrics)

    s = sub.add_parser("ask", help="ask the chatbot a question")
    s.add_argument("question")
    s.add_argument("--token")
    s.set_defaults(fn=cmd_ask)

    s = sub.add_parser("analyze", help="analyse a customer message with attached files (OCR + compare)")
    s.add_argument("--customer", required=True)
    s.add_argument("--message")
    s.add_argument("--case")
    s.add_argument("--token")
    s.add_argument("files", nargs="*")
    s.set_defaults(fn=cmd_analyze)
    s = sub.add_parser("ticket-create", help="turn a conversation (JSON file of {role,text}) into ticket(s)")
    s.add_argument("conversation"); s.add_argument("--customer", required=True)
    s.add_argument("--conversation-id"); s.add_argument("--profile", help="JSON, e.g. {\"email\": \"a@b.com\"}")
    s.add_argument("--case"); s.add_argument("--token"); s.set_defaults(fn=cmd_ticket_create)
    s = sub.add_parser("ticket-show", help="show a ticket or its masked handoff summary")
    s.add_argument("ticket_id"); s.add_argument("--summary", action="store_true"); s.add_argument("--token")
    s.set_defaults(fn=cmd_ticket_show)
    s = sub.add_parser("ticket-list"); s.add_argument("--status"); s.add_argument("--team"); s.add_argument("--agent")
    s.add_argument("--token"); s.set_defaults(fn=cmd_ticket_list)
    s = sub.add_parser("ticket-settings", help="show, or change at runtime, SLA/calendar/teams settings")
    s.add_argument("--patch", help="JSON patch, e.g. {\"calendar\": {\"holidays\": [\"2026-12-25\"]}}")
    s.add_argument("--reason"); s.add_argument("--new-tickets-only", action="store_true"); s.add_argument("--token")
    s.set_defaults(fn=cmd_ticket_settings)
    s = sub.add_parser("ticket-agent", help="add an agent or change availability")
    s.add_argument("agent_id"); s.add_argument("--team"); s.add_argument("--name"); s.add_argument("--skills")
    s.add_argument("--capacity", type=int, default=5)
    s.add_argument("--status", choices=["available", "busy", "away", "offline"]); s.add_argument("--token")
    s.set_defaults(fn=cmd_ticket_agent)
    sub.add_parser("media-purge", help="delete uploads past retention now").set_defaults(fn=cmd_media_purge)
    sub.add_parser("media-status", help="case / job / stored-file counts").set_defaults(fn=cmd_media_status)

    s = sub.add_parser("rag-ingest", help="ingest a folder of .md/.txt/.html documents (+ .meta.json sidecars)")
    s.add_argument("directory"); s.add_argument("--token"); s.set_defaults(fn=cmd_rag_ingest)
    s = sub.add_parser("rag-ask", help="ask the knowledge assistant (cited, access-controlled, date-aware)")
    s.add_argument("question"); s.add_argument("--level"); s.add_argument("--region"); s.add_argument("--product")
    s.add_argument("--as-of", help="YYYY-MM-DD: answer from the policy in force on that date")
    s.add_argument("--debug", action="store_true"); s.add_argument("--token"); s.set_defaults(fn=cmd_rag_ask)
    s = sub.add_parser("rag-docs", help="list documents with their metadata"); s.add_argument("--token")
    s.set_defaults(fn=cmd_rag_docs)
    s = sub.add_parser("rag-withdraw", help="withdraw a document (or one version) from retrieval")
    s.add_argument("doc_id"); s.add_argument("--version"); s.add_argument("--token"); s.set_defaults(fn=cmd_rag_withdraw)

    s = sub.add_parser("sentiment", help="analyse a customer message in its conversation; escalate / schedule / adapt tone")
    s.add_argument("text"); s.add_argument("--conversation", required=True); s.add_argument("--customer", required=True)
    s.add_argument("--reply", help="the business reply to wrap in an adapted tone"); s.add_argument("--token")
    s.set_defaults(fn=cmd_sent_message)
    s = sub.add_parser("escalations", help="list sentiment escalations (on-call queue, scheduled follow-ups)")
    s.add_argument("--queue", choices=["agent", "oncall"]); s.add_argument("--status"); s.add_argument("--token")
    s.set_defaults(fn=cmd_sent_queue)
    s = sub.add_parser("escalation-ack", help="acknowledge (or --resolve) an escalation")
    s.add_argument("id", type=int); s.add_argument("--resolve", action="store_true"); s.add_argument("--note"); s.add_argument("--token")
    s.set_defaults(fn=cmd_sent_ack)
    s = sub.add_parser("sentiment-settings", help="show or change (admin) hours, holidays and thresholds at runtime")
    s.add_argument("--patch"); s.add_argument("--reason"); s.add_argument("--token"); s.set_defaults(fn=cmd_sent_settings)

    s = sub.add_parser("chat", help="send one customer message through the multilingual conversation layer")
    s.add_argument("text"); s.add_argument("--customer", required=True); s.add_argument("--channel", default="web")
    s.add_argument("--session"); s.add_argument("--token"); s.set_defaults(fn=cmd_chat)
    s = sub.add_parser("chat-sessions", help="list chat sessions, or show one (--id) with its masked turns and summary")
    s.add_argument("--id"); s.add_argument("--customer"); s.add_argument("--status"); s.add_argument("--token")
    s.set_defaults(fn=cmd_chat_sessions)
    s = sub.add_parser("chat-settings", help="show or change (admin) languages, thresholds and session timings at runtime")
    s.add_argument("--patch"); s.add_argument("--reason"); s.add_argument("--token"); s.set_defaults(fn=cmd_chat_settings)

    s = sub.add_parser("serve", help="run the platform API and web apps (customer chat at /chat/<org>, staff console at /console)")
    s.add_argument("--host", default="127.0.0.1"); s.add_argument("--port", type=int, default=8080); s.set_defaults(fn=cmd_serve)
    s = sub.add_parser("org-create", help="create an organisation and its owner (password from KB_OWNER_PASSWORD or prompt)")
    s.add_argument("name"); s.add_argument("slug"); s.add_argument("email"); s.set_defaults(fn=cmd_org_create)
    s = sub.add_parser("seed-demo", help="seed a demo organisation through the real import and chat paths (development only)")
    s.add_argument("--slug", default="northwind"); s.set_defaults(fn=cmd_seed_demo)

    s = sub.add_parser("simulate", help="replay failure scenarios on a simulated clock")
    s.add_argument("scenario", nargs="*")
    s.set_defaults(fn=cmd_simulate)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(args.log_level if args.cmd != "simulate" else "WARNING", args.json_logs)
    try:
        return args.fn(args)
    except AuthError as exc:
        print(f"error {exc.status}: {exc}", file=sys.stderr)
        return 3 if exc.status == 403 else 2
    except (ValueError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
