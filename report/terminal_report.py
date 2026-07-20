from typing import List
from models.finding import Finding

WEIGHTS = {
    'stack_recursion':              30,
    'stack_overflow_risk':          30,
    'stack_bss_zero_gap':           30,  # CRITICAL — zero gap between BSS and stack section
    'stack_declared_too_small':     25,  # WARNING  — depth ratio too high with zero margin
    'isr_calls_blocking_function':  25,  # WARNING  — ISR calls HAL_Delay / polling HAL
    'itcm_overflow_risk':           25,
    'dma_bus_contention':          20,
    'isr_in_flash':                15,
    'flash_fragmentation':         15,  # INFO     — hot functions spread across Flash
    'no_explicit_stack_section':   10,
    'unaligned_dma_buffer':        10,
    'isr_always_in_flash':          0,  # INFO only — hardware constraint, not a bug
    'isr_in_flash_info':            0,  # INFO only — no ITCM chip, hardware constraint
    'stack_in_sram_not_ccm':        0,  # INFO only — improvement opportunity
    'stack_in_ccm_good':            0,  # INFO only — positive finding
    'stack_in_dtcm_confirmed':      0,  # INFO only — positive finding
    'explicit_stack_found':         0,  # INFO only — positive finding
    'dma_buffers_correctly_placed': 0,  # INFO only — positive finding
    'dma_buffers_in_sram2_correct': 0,  # INFO only — positive finding
    'isr_in_itcm_confirmed':        0,  # INFO only — positive finding
    'hot_functions_in_itcm':        0,  # INFO only — positive finding
    'itcm_section_budget':          0,  # INFO only — positive finding
}

def compute_score(findings: List[Finding]) -> int:
    penalty = sum(WEIGHTS.get(f.rule, 0) for f in findings)
    return max(0, 100 - penalty)

def print_terminal_report(
    findings: List[Finding],
    score: int,
    dynamic_profile: dict = None
):
    print("\n====================================================")
    print(" FIRMWARE EFFICIENCY REPORT")
    print("====================================================")
    print(f"\nOVERALL SCORE: {score} / 100")
    
    if findings:
        deductions = ", ".join(f"{f.rule} (-{WEIGHTS.get(f.rule, 0)})" for f in findings)
        print(f"  Deductions: {deductions}")
        
    print("\n--------------------------------------------------")
    num_critical = sum(1 for f in findings if f.severity == 'CRITICAL')
    num_warn = sum(1 for f in findings if f.severity == 'WARNING')
    num_info = sum(1 for f in findings if f.severity == 'INFO')
    
    print(f"FINDINGS ({len(findings)} total: {num_critical} critical, {num_warn} warnings, {num_info} info)")
    print("--------------------------------------------------")
    
    for f in sorted(findings, key=lambda x: {'CRITICAL': 0, 'WARNING': 1, 'INFO': 2}[x.severity]):
        print(f"\n[{f.severity}] {f.tag} {f.rule}")
        print(f"  {f.message.replace(chr(10), chr(10)+'  ')}")
        if f.fix:
            print(f"  Fix: {f.fix}")
            
    if dynamic_profile:
        print("\n--------------------------------------------------")
        print("DYNAMIC PROFILE [SIMULATED - Renode, functional only]")
        print("--------------------------------------------------")
        total_instructions = sum(dynamic_profile.values())
        if total_instructions == 0:
            print("  Trace empty or no functions resolved.")
        else:
            sorted_profile = sorted(dynamic_profile.items(), key=lambda x: x[1], reverse=True)
            for func_name, count in sorted_profile[:10]:
                pct = (count / total_instructions) * 100
                hot_tag = " (HOT)" if pct > 10.0 else ""
                print(f"  {func_name: <20}: {count:,} instrs - {pct:.1f}% of total{hot_tag}")
            
            print("\n  NOTE: Simulated execution (Renode) provides accurate control flow but")
            print("  does NOT model cache effects or bus arbitration. Timing is functional only.")

    print("\n====================================================")
