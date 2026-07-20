from typing import Dict, Set, Tuple, List

def worst_case_stack_depth(
    call_graph: Dict[str, Set[str]],
    stack_usage: Dict[str, int],
    entry: str,
    visited: Set[str] = None
) -> Tuple[int, List[str], bool]:
    """
    Returns (max_bytes, call_chain, has_recursion).
    has_recursion=True means depth is unbounded — flag separately.
    """
    if visited is None:
        visited = set()
    if entry in visited:
        return (0, [entry], True)   # cycle detected
        
    visited = visited | {entry}
    own = stack_usage.get(entry, 0)
    callees = call_graph.get(entry, set())
    
    if not callees:
        return (own, [entry], False)

    best_depth = 0
    best_chain = []
    best_recurse = False
    
    for callee in callees:
        depth, chain, recurse = worst_case_stack_depth(
            call_graph, stack_usage, callee, visited
        )
        if depth > best_depth or recurse:
            best_depth = depth
            best_chain = chain
            best_recurse = recurse

    total = own + best_depth
    return (total, [entry] + best_chain, best_recurse)

def analyze_all_stacks(call_graph: Dict[str, Set[str]], stack_usage: Dict[str, int], entry_points: List[str]) -> Tuple[int, List[str], bool]:
    """
    Finds the absolute worst-case stack depth among all known entry points.
    """
    max_d = 0
    max_c = []
    has_rec = False
    
    for ep in entry_points:
        d, c, r = worst_case_stack_depth(call_graph, stack_usage, ep)
        if d > max_d or r:
            max_d = d
            max_c = c
            has_rec = r
            
    return max_d, max_c, has_rec
