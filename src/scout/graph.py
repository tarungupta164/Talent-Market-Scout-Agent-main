"""StateGraph wiring (docs/03-STATE-MACHINE.md)."""

import logging
import time
from functools import partial

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from scout import models, nodes
from scout.models import ScoutState

log = logging.getLogger(__name__)

# our own classes may be stored in checkpoints; nothing else is allowed
ALLOWED = [
    (models.__name__, n) for n, c in vars(models).items() if isinstance(c, type) and c.__module__ == models.__name__
]


def _timed(name: str, fn):
    """Log how long a node takes and tell the interface which node is running."""

    def run(state, config: RunnableConfig):
        on_node = (config or {}).get("configurable", {}).get("on_node")
        if on_node:
            on_node(name)
        start = time.perf_counter()
        try:
            return fn(state, config) if name == "tools" else fn(state)
        finally:
            log.info("node=%s seconds=%.1f", name, time.perf_counter() - start)

    return run


def build_graph(deps: nodes.Deps, checkpointer=None):
    g = StateGraph(ScoutState)
    g.add_node("intake", _timed("intake", partial(nodes.intake, deps=deps)))
    g.add_node("clarify", _timed("clarify", nodes.clarify))
    g.add_node("plan", _timed("plan", partial(nodes.plan, deps=deps)))
    g.add_node("approve_plan", _timed("approve_plan", nodes.approve_plan))
    g.add_node("fetch_agent", _timed("fetch_agent", partial(nodes.fetch_agent, deps=deps)))
    tool_node = ToolNode([deps.search_tool], handle_tool_errors=False)
    g.add_node("tools", _timed("tools", tool_node.invoke))
    g.add_node("collect", _timed("collect", nodes.collect))
    g.add_node("broaden", _timed("broaden", nodes.broaden))
    g.add_node("analyse_batch", _timed("analyse_batch", partial(nodes.analyse_batch, deps=deps)))
    g.add_node("aggregate", _timed("aggregate", partial(nodes.aggregate, deps=deps)))
    g.add_node("write_brief", _timed("write_brief", partial(nodes.write_brief, deps=deps)))

    g.add_edge(START, "intake")
    g.add_conditional_edges("intake", nodes.route_after_intake, ["clarify", "plan", "write_brief"])
    g.add_edge("clarify", "intake")
    g.add_edge("plan", "approve_plan")
    g.add_conditional_edges("approve_plan", nodes.route_after_approval, ["plan", "fetch_agent"])
    g.add_conditional_edges("fetch_agent", nodes.route_after_fetch_agent, ["tools", "collect"])
    g.add_conditional_edges("tools", nodes.route_after_tools, ["fetch_agent", "collect"])
    after_collect = ["broaden", "analyse_batch", "aggregate", "write_brief"]
    g.add_conditional_edges("collect", nodes.route_after_collect, after_collect)
    g.add_edge("broaden", "fetch_agent")
    g.add_edge("analyse_batch", "aggregate")
    g.add_conditional_edges("aggregate", nodes.route_after_aggregate, ["broaden", "write_brief"])
    g.add_edge("write_brief", END)
    saver = checkpointer or MemorySaver()
    saver.serde = JsonPlusSerializer(allowed_msgpack_modules=ALLOWED)
    return g.compile(checkpointer=saver)
