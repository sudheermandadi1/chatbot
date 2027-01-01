from dataclasses import dataclass


@dataclass(frozen=True)
class RetrievalConfig:
    vector_candidates: int = 20
    keyword_candidates: int = 20
    initial_memory_limit: int = 10
    initial_summary_limit: int = 5
    rrf_k: int = 60
    vector_weight: float = 1.0
    keyword_weight: float = 1.0
    min_vector_similarity: float = 0.20
    max_tool_calls: int = 6
    max_tool_rounds: int = 3
    max_total_memory_results: int = 30
    max_history_results: int = 10
    max_conversation_messages: int = 20


DEFAULT_CONFIG = RetrievalConfig()
