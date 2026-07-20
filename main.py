import argparse
import sys
from collections import defaultdict
from parsers.map_parser import parse_map_file, parse_map_special_symbols
from parsers.ld_parser import parse_ld_file, parse_ld_symbols, MemoryRegion
from parsers.su_parser import parse_su_files
from parsers.startup_parser import parse_startup_file
from parsers.elf_parser import run_objdump_disassembly
from models.chip_profile import load_chip_profile
from analysis.region_classifier import classify_address
from analysis.call_graph import build_call_graph_from_disassembly
from analysis.stack_analyzer import analyze_all_stacks
from analysis.rules.isr_placement import check_isr_placement
from analysis.rules.itcm_overflow import check_itcm_overflow
from analysis.rules.stack_risk import check_stack_risk
from analysis.rules.dma_alignment import check_dma_alignment
from analysis.rules.bus_contention import check_bus_contention
from analysis.rules.stack_section import check_no_stack_section
from analysis.rules.chip_specific import check_no_itcm_chip, check_stack_in_sram_not_ccm
from analysis.rules.stack_bss_proximity import check_stack_bss_proximity
from analysis.rules.isr_blocking_calls import check_isr_blocking_calls
from analysis.rules.flash_fragmentation import check_flash_fragmentation
from report.terminal_report import compute_score, print_terminal_report

def main():
    parser = argparse.ArgumentParser(description="Firmware Efficiency Analyzer")
    parser.add_argument('--elf', type=str, required=True, help="Path to firmware.elf")
    parser.add_argument('--map', type=str, required=True, help="Path to firmware.map")
    parser.add_argument('--ld', type=str, required=True, help="Path to linker script (.ld)")
    parser.add_argument('--chip', type=str, required=True, help="Path to chip profile YAML")
    parser.add_argument('--su-dir', type=str, help="Directory containing .su files")
    parser.add_argument('--startup', type=str, help="Path to startup_*.s assembly file")
    parser.add_argument('--freq-mhz', type=float, help="MCU Frequency in MHz")
    parser.add_argument('--renode-trace', type=str, help="Path to pre-generated Renode trace file")
    parser.add_argument('--renode-repl', type=str, help="Path to Renode .repl platform description to run live simulation")
    parser.add_argument('--renode-sim-ms', type=int, default=2000, help="Duration to run Renode simulation in ms")
    parser.add_argument('--hot-funcs', type=str, help="Path to text file listing hot function names (one per line)")
    
    args = parser.parse_args()
    
    try:
        symbols = parse_map_file(args.map)
        linker_symbols = parse_map_special_symbols(args.map)  # _estack, __bss_end__, etc.
        linker_regions = parse_ld_file(args.ld)
        ld_symbols = parse_ld_symbols(args.ld)  # resolves ORIGIN()+LENGTH() expressions
        # Merge: map file values take priority (they're the actual linked result)
        merged_linker_symbols = {**ld_symbols, **linker_symbols}
        chip_profile = load_chip_profile(args.chip)
        
        # Filter veneer symbols (linker-generated trampolines)
        symbols = [sym for sym in symbols if not sym.name.endswith('_veneer')]

        
        stack_usage = parse_su_files(args.su_dir) if args.su_dir else {}
        isr_names = parse_startup_file(args.startup) if args.startup else []
        
        disassembly = run_objdump_disassembly(args.elf)
        call_graph = build_call_graph_from_disassembly(disassembly)

        # Parse hot functions list (optional, for flash fragmentation analysis)
        hot_func_names = []
        if args.hot_funcs:
            try:
                with open(args.hot_funcs, 'r', encoding='utf-8') as hf:
                    for line in hf:
                        line = line.strip()
                        if line and not line.startswith('#'):
                            hot_func_names.append(line)
            except Exception as e:
                print(f"Warning: could not read --hot-funcs file: {e}")
    except Exception as e:
        print(f"Error loading inputs: {e}")
        sys.exit(1)
        
    chip_regions = chip_profile.get('memory_regions', {})
    
    # Phase 2 & 3 Analysis
    findings = []
    
    freq_mhz = args.freq_mhz or chip_profile.get('clock_max_mhz', 100)
    
    # Rule 1: ISR placement
    if isr_names:
        findings.extend(check_isr_placement(isr_names, symbols, linker_regions, chip_regions, chip_profile, freq_mhz))

    # Rule 10: ISR calls blocking function (HAL_Delay, HAL_UART_Transmit, etc.)
    if isr_names:
        findings.extend(check_isr_blocking_calls(isr_names, call_graph))

    # Rule 11: Flash fragmentation — hot function cache locality
    if hot_func_names:
        findings.extend(check_flash_fragmentation(hot_func_names, symbols))
        
    # Rule 2: Bus Contention
    findings.extend(check_bus_contention(symbols, linker_regions, chip_regions, chip_profile, merged_linker_symbols))

    # Rule 3: ITCM Overflow
    findings.extend(check_itcm_overflow(symbols, linker_regions, chip_regions))
    
    # Rule 5: DMA Alignment
    findings.extend(check_dma_alignment(symbols, chip_regions, chip_profile))
    
    # Rule 6: No explicit stack section (Test_1 scenario)
    findings.extend(check_no_stack_section(linker_regions, merged_linker_symbols, chip_regions))
    
    # Rule 7: Chip-specific — no ITCM on STM32F407 family
    if isr_names:
        findings.extend(check_no_itcm_chip(isr_names, chip_profile))
    
    # Rule 8: Stack in SRAM when CCM is available
    findings.extend(check_stack_in_sram_not_ccm(merged_linker_symbols, chip_profile, chip_regions))
    
    # Rule 4: Stack Risk
    entry_points = set(isr_names)
    entry_points.add('main')
    valid_ep = [ep for ep in entry_points if ep in call_graph or ep in stack_usage]
    
    max_d, max_c, has_rec = 0, [], False
    isr_max_d, isr_max_c = 0, []
    main_max_d, main_max_c = 0, []
    
    if valid_ep:
        # Overall worst case
        max_d, max_c, has_rec = analyze_all_stacks(call_graph, stack_usage, valid_ep)
        
        # ISR entry points only (for preemption math)
        isr_eps = [ep for ep in isr_names if ep in call_graph or ep in stack_usage]
        if isr_eps:
            isr_max_d, isr_max_c, _ = analyze_all_stacks(call_graph, stack_usage, isr_eps)
        
        # Main entry point only
        if 'main' in call_graph or 'main' in stack_usage:
            main_max_d, main_max_c, _ = analyze_all_stacks(call_graph, stack_usage, ['main'])
        
        # ---------------------------------------------------------------------------
        # Stack capacity resolution — priority order:
        #
        #  1. _Min_Stack_Size from the map file (most explicit, now correctly parsed
        #     for short hex values like 0x400 that were previously silently skipped).
        #
        #  2. __stack_end - __stack_start: both emitted by CubeMX-style scripts that
        #     declare a named .stack section with explicit start/end markers.
        #
        #  3. _estack - __stack_start: _estack is the hardware initial SP (top of RAM);
        #     __stack_start marks the bottom of the reserved section. Their difference
        #     is exactly the reserved stack region.
        #
        #  4. _estack - __bss_end__: implicit headroom when no named stack section
        #     exists. This is the worst-case available space; BSS growth silently
        #     reduces it (see stack_bss_proximity rule).
        #
        #  5. 4096 bytes — last-resort default. Printed as a warning so the user
        #     knows the analysis may be unreliable.
        # ---------------------------------------------------------------------------
        def resolve_stack_capacity(syms: dict) -> tuple:
            """Returns (capacity_bytes, source_description)."""
            # Priority 1: explicit _Min_Stack_Size
            if '_Min_Stack_Size' in syms and syms['_Min_Stack_Size'] > 0:
                return syms['_Min_Stack_Size'], '_Min_Stack_Size from map/ld'

            # Priority 2: __stack_end - __stack_start (named section markers)
            s_start = syms.get('__stack_start', 0)
            s_end   = syms.get('__stack_end',   0)
            if s_end > s_start > 0:
                return s_end - s_start, '__stack_end - __stack_start'

            # Priority 3: _estack - __stack_start
            estack = syms.get('_estack', 0)
            if estack > s_start > 0:
                return estack - s_start, '_estack - __stack_start'

            # Priority 4: _estack - __bss_end__ (implicit headroom)
            bss_end = syms.get('__bss_end__', syms.get('_ebss', 0))
            if estack > bss_end > 0:
                return estack - bss_end, '_estack - __bss_end__ (implicit headroom — BSS growth reduces this)'

            # Priority 5: hardcoded default
            import sys
            print('[WARNING] Could not determine stack capacity from map/ld symbols; '
                  'using fallback 4096 bytes. Provide _Min_Stack_Size in your linker '
                  'script for accurate analysis.', file=sys.stderr)
            return 4096, 'fallback default'

        stack_cap, stack_cap_src = resolve_stack_capacity(merged_linker_symbols)
        findings.extend(check_stack_risk(max_d, max_c, has_rec, stack_cap, merged_linker_symbols, linker_regions, chip_regions, stack_cap_src=stack_cap_src))

    # Rule 9: Stack-BSS proximity (zero gap detection — Test 5 pattern)
    findings.extend(check_stack_bss_proximity(
        merged_linker_symbols, linker_regions, chip_regions, chip_profile,
        symbols, max_d, max_c,
        isr_max_d, isr_max_c,
        main_max_d, main_max_c,
    ))
        
    dynamic_profile = None
    if args.renode_repl:
        from simulation.renode_runner import run_renode_trace, parse_renode_trace
        print(f"Running Renode live simulation for {args.renode_sim_ms}ms...")
        trace_file = run_renode_trace(args.elf, args.renode_repl, args.renode_sim_ms)
        dynamic_profile = parse_renode_trace(trace_file, symbols)
    elif args.renode_trace:
        from simulation.renode_runner import parse_renode_trace
        dynamic_profile = parse_renode_trace(args.renode_trace, symbols)
        
    score = compute_score(findings)
    print_terminal_report(findings, score, dynamic_profile)
    
    # Phase 1: Memory Map
    usage_by_region = defaultdict(int)
    for sym in symbols:
        region = classify_address(sym.address, linker_regions, chip_regions)
        usage_by_region[region] += sym.size
        
    print("--------------------------------------------------")
    print("MEMORY MAP SUMMARY [STATIC]")
    print("--------------------------------------------------")
    
    all_regions = list(linker_regions.keys())
    for r in chip_regions:
        if r not in all_regions:
            all_regions.append(r)
            
    for region_name in all_regions:
        usage = usage_by_region[region_name]
        
        capacity = 0
        if region_name in linker_regions:
            capacity = linker_regions[region_name].length
        elif region_name in chip_regions:
            capacity = chip_regions[region_name].get('size_kb', 0) * 1024
            
        if capacity > 0:
            percentage = (usage / capacity) * 100
            print(f"  {region_name: <7}: {usage:,} / {capacity:,} bytes ({percentage:.1f}%)")
        else:
            if usage > 0:
                print(f"  {region_name: <7}: {usage:,} bytes (unknown capacity)")

    unknown_usage = usage_by_region.get('UNKNOWN', 0)
    if unknown_usage > 0:
        print(f"  UNKNOWN: {unknown_usage:,} bytes")

if __name__ == "__main__":
    main()
