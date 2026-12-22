"""IN SIMPLE WORDS:
The Agent 3 LangGraph: one conversation graph that every incoming message goes through (Agent 3's controller
first, Agents 1 and 2 only when needed). See builder.py (the wiring), nodes.py (the steps), state.py (the data)
and checkpointer.py (where each turn's graph checkpoint is saved)."""
