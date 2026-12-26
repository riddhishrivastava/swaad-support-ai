# Architecture

How one customer message moves through Swaad Support AI. The boxes in the middle are the LangGraph graph in `swaad/agents/graph.py`.

```mermaid
flowchart TD
    UI["Streamlit UI"] --> API["FastAPI"]
    API --> CD["check_decisions"]
    CD --> REC["receptionist<br/>(picks a route)"]
    REC --> ORD["order desk"]
    REC --> REF["refund desk"]
    REC --> POL["policy desk"]
    REC --> HO["handoff ticket"]
    REC --> FIX["fixed reply / refuse"]
    ORD --> GR{"guardrail check<br/>(code only)"}
    REF --> GR
    POL --> GR
    GR -->|ok| END(["reply"])
    GR -->|"fails once: retry the same desk"| ORD & REF & POL
    GR -->|"fails twice"| HO
    GR -->|"refund needs a person"| HA["human approval<br/>(admin page)"]
    ORD & REF -.-> TOOLS["tools + rulebook<br/>(code decides the amount)"]
    POL -.-> RAG["help docs in Chroma"]
    TOOLS -.-> PG[("PostgreSQL")]
    API -.-> MEM[("PostgresSaver<br/>chat memory")]
    MCP["MCP server<br/>5 read-only tools"] -.-> TOOLS
```

Notes:
- Solid arrows are the path of a message. Dotted arrows are calls to a store or to code.
- The receptionist and the desks are the only places a language model is used. The tools, the refund rulebook and the guardrail are plain Python.
- The cancel question ("Cancel order X? yes or no") is a LangGraph `interrupt` inside the tool, so it is not drawn as a node.
- The retry goes back to the desk that wrote the reply, not to the receptionist (the picture draws it to all three desks).
- The MCP server does not use the graph or a model: the client's own model talks, our tools decide.
- This diagram was checked by reading only. Check that GitHub renders it after the push.
