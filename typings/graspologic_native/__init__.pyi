# Types for the two functions of the compiled graspologic_native extension this repository calls
# (ai_council_plugins.graph_analytics). The wheel ships no stubs, so pyright sees nothing in the
# .so; the signatures are the extension's own `__text_signature__` and docstrings (version 1.3.1).

def leiden(
    edges: list[tuple[str, str, float]],
    starting_communities: dict[str, int] | None = None,
    resolution: float = 1.0,
    randomness: float = 0.001,
    iterations: int = 1,
    use_modularity: bool = True,
    seed: int | None = None,
    trials: int = 1,
    max_local_moving_iterations: int | None = None,
) -> tuple[float, dict[str, int]]: ...
def modularity(
    edges: list[tuple[str, str, float]],
    communities: dict[str, int],
    resolution: float = 1.0,
) -> float: ...
