import structlog, logging, sys
from contextvars import ContextVar

_ctx: ContextVar[dict] = ContextVar("ctx", default={})

def configure_logging():
    logging.basicConfig(stream=sys.stdout, level=logging.INFO)
    # Default HTTP logs include raw paths, calendar IDs and query strings.
    for name in ("uvicorn.access", "httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.contextvars.merge_contextvars,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
    )

log = structlog.get_logger()

def bind_req_ctx(**kw):
    base = _ctx.get().copy()
    base.update(kw)
    structlog.contextvars.bind_contextvars(**base)
    _ctx.set(base)

def clear_req_ctx():
    structlog.contextvars.clear_contextvars()
    _ctx.set({})
