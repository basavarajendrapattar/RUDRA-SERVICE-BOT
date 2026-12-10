"""Generative-AI orchestration for the customer-service platform.

providers   - LLM interface; Anthropic adapter (stdlib urllib) and a deterministic offline provider
tools       - tools the model may call; customer scope and confirmation are enforced server-side
verifier    - checks every reply against tool results before the customer sees it
orchestrator- the per-message loop: guard, context, tools, RAG, model, verify, escalate, log
"""
