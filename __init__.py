"""ja-render: repair Chinese in chat output by re-rendering the affected paragraph.

A replacement for the table gate, not an addition to it: one mechanism instead of
two. There is no glyph map and no substitution stage. A paragraph is sent to a local
translation model only when it contains a CJK character Japanese cannot spell (or is
not Japanese at all), and the model's rendering replaces it after a deterministic
check that no inline span or identifier changed.

Enable this *instead of* ``lang-gate``. Both register ``transform_llm_output``, the
first plugin to return a non-empty string wins, and core does not chain, so running
both would leave one of them silently dead.

``render_hold_stream`` (default true) decides how the rewrite reaches the user. True
holds the whole turn: no token streaming, no commentary, one final at the end. False
streams the reply as written and lets the desktop swap the bubble for the rewritten
text when the turn completes, so only the contaminated paragraph visibly changes.
"""

import logging

from . import engine

logger = logging.getLogger(__name__)


def register(ctx):
    getter = getattr(ctx, "get_config", None)
    if callable(getter):
        engine.configure(getter)
    hold = engine.hold_stream_enabled(getter if callable(getter) else None)
    ctx.register_hook("transform_llm_output", engine.fix_response, hold_stream=hold)
    logger.info("ja-render registered on transform_llm_output (hold_stream=%s)", hold)
