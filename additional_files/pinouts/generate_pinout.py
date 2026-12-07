#!/usr/bin/env python3
"""
Generate pinout_table.json from variant.h files.

Usage:
    python3 generate_pinout.py [-t template.json] [--pinmap-report path] [variants_directory] [output_file]

Arguments:
    -t template.json: JSON file with defines structure (default: none)
    --pinmap-report: Path to the pin map translation report file
                     (default: <output_file>.pinmap_report.txt)
    variants_directory: Path to variants directory (default: ./variants)
    output_file: Output JSON file (default: pinout_table.json)

Output:
    Creates pinout_table.json in current directory
    Creates <output_file>.pinmap_report.txt with the pin map translation report

Examples:
    python3 generate_pinout.py /path/to/meshtastic/variants
    python3 generate_pinout.py -t defines_structure.json /path/to/meshtastic/variants
    python3 generate_pinout.py -t template.json ./variants output.json
"""

import sys
import os
import re
import argparse
from pathlib import Path
from collections import defaultdict
import json
from datetime import datetime


def find_variant_h_files(variants_dir):
    """Find all variant.h files and platformio.ini files in the variants directory."""
    variants_path = Path(variants_dir)
    if not variants_path.exists():
        raise FileNotFoundError(f"Variants directory not found: {variants_dir}")

    # Find all variant.h files
    variant_files = list(variants_path.rglob("variant.h"))

    # Find all platformio.ini files
    platformio_files = list(variants_path.rglob("platformio.ini"))

    print(f"📁 Found {len(variant_files)} variant.h files and {len(platformio_files)} platformio.ini files")

    return variant_files, platformio_files


def parse_platformio_ini(platformio_file):
    """Parse a platformio.ini file and extract all environment sections.

    Returns:
        dict: {env_name: {section_content_dict}}
    """
    import configparser

    config = configparser.ConfigParser()
    config.read(platformio_file, encoding='utf-8')

    environments = {}
    for section in config.sections():
        if section.startswith('env:'):
            env_name = section[4:]  # Remove 'env:' prefix
            environments[env_name] = dict(config.items(section))

    return environments


def find_all_environments(variants_dir):
    """Find all [env:...] sections in all platformio.ini files.

    Returns:
        list of dict: [{'env_name': str, 'platformio_ini': Path, 'section_data': dict}, ...]
    """
    variants_path = Path(variants_dir)
    if not variants_path.exists():
        raise FileNotFoundError(f"Variants directory not found: {variants_dir}")

    # Find all platformio.ini files
    platformio_files = list(variants_path.rglob("platformio.ini"))

    all_environments = []

    for platformio_file in platformio_files:
        try:
            envs = parse_platformio_ini(platformio_file)
            for env_name, section_data in envs.items():
                all_environments.append({
                    'env_name': env_name,
                    'platformio_ini': platformio_file,
                    'section_data': section_data
                })
        except Exception as e:
            print(f"⚠️  Error parsing {platformio_file}: {e}")

    print(f"🔍 Found {len(all_environments)} environment sections in {len(platformio_files)} platformio.ini files")

    return all_environments


def find_variant_path_for_env(env_name, section_data, variants_dir, all_sections_cache=None):
    """Find the path to variant.h for an environment.

    Args:
        env_name: Environment name (without 'env:' prefix)
        section_data: Dict of section key-value pairs from platformio.ini
        variants_dir: Path to variants directory
        all_sections_cache: Optional cache of all sections {env_name: section_data} for resolving extends

    Returns:
        Path to variant.h directory, or None if not found
    """
    variants_path = Path(variants_dir)

    # Helper: extract variant path from build_flags
    def extract_from_build_flags(build_flags_value):
        if not build_flags_value:
            return None

        # Handle multi-line build_flags
        lines = build_flags_value.split('\n') if isinstance(build_flags_value, str) else [build_flags_value]

        for line in lines:
            # Look for -I variants/xxx/yyy pattern (with or without space after -I)
            match = re.search(r'-I\s*variants/([^\s]+)', line)
            if match:
                variant_path = match.group(1)
                variant_full_path = variants_path / variant_path
                if variant_full_path.exists():
                    return variant_full_path
        return None

    # Step 1: Check build_flags in current section
    if 'build_flags' in section_data:
        path = extract_from_build_flags(section_data['build_flags'])
        if path:
            return path

    # Step 2: Check extends (recursively)
    if 'extends' in section_data and all_sections_cache:
        extends_value = section_data['extends']
        # Handle multiple extends: "base1, base2" - first has highest priority
        parents = [p.strip() for p in extends_value.split(',')]

        for parent in parents:
            # Normalize parent name - remove 'env:' prefix if present, and strip whitespace
            parent_key = parent[4:] if parent.startswith('env:') else parent
            parent_key = parent_key.strip()  # Remove any leading/trailing whitespace
            if parent_key in all_sections_cache:
                parent_section = all_sections_cache[parent_key]
                path = find_variant_path_for_env(parent_key, parent_section, variants_dir, all_sections_cache)
                if path:
                    return path

    # Step 3: Not found
    return None


def extract_pins_from_arduino(pins_file):
    """Extract pin definitions from pins_arduino.h file.

    Parses patterns like:
        static const uint8_t MISO = 39;
        static const uint8_t MOSI = 40;
        const int RX = 5;
    """
    pins = {}
    try:
        with open(pins_file, 'r', encoding='utf-8', errors='ignore') as f:
            content = f.read()

        # Match: [static] [const] <type> NAME = value;
        # Type can be: uint8_t, int, unsigned char, etc.
        # Pattern matches: const, uint8_t, int, unsigned long, etc.
        pattern = r'(?:static\s+)?(?:const\s+)?(\w+(?:\s+\w+)?)\s+(\w+)\s*=\s*(\d+)\s*;'

        for line in content.split('\n'):
            match = re.match(pattern, line.strip())
            if match:
                var_type = match.group(1)
                name = match.group(2)
                value = match.group(3)
                pins[name] = value

        if pins:
            print(f"    📌 Found {len(pins)} pins in {pins_file.name}")

    except Exception as e:
        print(f"⚠️  Error reading {pins_file}: {e}")

    return pins


def extract_defines_from_file(file_path, pins_arduino=None):
    """Extract all #define statements from a variant.h file.

    Args:
        file_path: Path to variant.h file
        pins_arduino: Optional dict of pin values from pins_arduino.h
    """
    defines = {}
    try:
        with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
            content = f.read()

        # Match #define statements
        # Pattern: #define NAME value
        pattern = r'^\s*#\s*define\s+(\w+)\s+(.+?)\s*(?://.*|/\*.*\*/)?$'

        for line in content.split('\n'):
            match = re.match(pattern, line.strip())
            if match:
                name = match.group(1)
                value = match.group(2).strip()
                # Remove trailing comments from value
                value = re.sub(r'\s*//.*$', '', value).strip()
                value = re.sub(r'\s*/\*.*\*/\s*$', '', value).strip()

                # Resolve references to pins_arduino.h constants
                # If value is a name that exists in pins_arduino, substitute it
                if pins_arduino and value in pins_arduino:
                    value = pins_arduino[value]

                defines[name] = value

    except Exception as e:
        print(f"⚠️  Error reading {file_path}: {e}")

    return defines


def extract_digital_pin_map(variant_cpp_path):
    """Extract the g_ADigitalPinMap array definition from a variant.cpp file.

    The Arduino framework treats a pin define value as an index into
    g_ADigitalPinMap, so the script must resolve logical pin numbers the same
    way the compiler does.

    Supports both declaration forms found in real firmware trees:
        const uint32_t g_ADigitalPinMap[] = { ... };
        const uint32_t g_ADigitalPinMap[PINS_COUNT + 1] = { ... };
    References such as g_ADigitalPinMap[digitalPin] (no '=' after ']') are
    not definitions and are skipped. The array body is parsed positionally
    over the whole content (not line by line): comments are stripped first,
    then all numeric tokens (decimal and hex 0x.../0X...) are extracted;
    a trailing comma is allowed.

    Args:
        variant_cpp_path: Path to variant.cpp file

    Returns:
        list[int] | None: pin map (index = logical pin number, value =
        physical GPIO), or None if the file is missing or the definition is
        not found
    """
    cpp_path = Path(variant_cpp_path)
    if not cpp_path.exists():
        return None

    try:
        with open(cpp_path, 'r', encoding='utf-8', errors='ignore') as f:
            content = f.read()
    except Exception as e:
        print(f"⚠️  Error reading {cpp_path}: {e}")
        return None

    # Find the map definition: '[' ... ']' ... '=' — this rejects references
    # like g_ADigitalPinMap[digitalPin] (no '=' after ']'). The negative
    # lookahead (?![=!><]) rejects comparisons ('==', '!=', '>=', '<=') that
    # would otherwise be mistaken for a definition. Both actual declaration
    # forms are covered: empty '[]' and a size expression like
    # [PINS_COUNT + 1].
    brace_start = -1
    for match in re.finditer(r'g_ADigitalPinMap\s*\[[^\]]*\]\s*=(?![=!><])', content):
        brace_pos = content.find('{', match.end())
        if brace_pos == -1:
            continue
        # No ';' may appear between '=' and '{' — otherwise this is not an
        # array definition (guard against false positives like an element
        # assignment followed by other code)
        if ';' in content[match.end():brace_pos]:
            continue
        brace_start = brace_pos
        break

    if brace_start == -1:
        return None

    depth = 0
    brace_end = -1
    for i in range(brace_start, len(content)):
        if content[i] == '{':
            depth += 1
        elif content[i] == '}':
            depth -= 1
            if depth == 0:
                brace_end = i
                break

    if brace_end == -1:
        return None

    body = content[brace_start + 1:brace_end]

    # Strip comments (// to end of line, /* ... */ blocks)
    body = re.sub(r'/\*.*?\*/', ' ', body, flags=re.DOTALL)
    body = re.sub(r'//[^\n]*', ' ', body)

    # Extract all numeric tokens: decimal and hex (0x.../0X...).
    # Position = ordinal number of the value (0-based).
    values = []
    for token in re.findall(r'0[xX][0-9a-fA-F]+|\d+', body):
        try:
            values.append(int(token, 16) if token[:2].lower() == '0x' else int(token))
        except ValueError:
            continue

    return values


def _parse_pin_value_core(value):
    """Parse the numeric core of a define value string.

    Strips wrappers '(', ')', integer literal suffixes (ul/u/l in any case)
    and spaces; computes a sum of the form 'a + b' (both non-negative
    integers) if the core is a sum.

    Examples:
        '(22)'          -> 22
        '22'            -> 22
        '(64000000ul)'  -> 64000000
        '(-1)'          -> None (negative values are not translated)
        '(32 + 3)'      -> 35
        'true'          -> None

    Args:
        value: Define value string as extracted from variant.h

    Returns:
        int | None: numeric core, or None if the value is not a non-negative
        integer (possibly wrapped in parentheses / a sum)
    """
    if value is None:
        return None

    core = str(value).strip()

    # Strip outer wrapper parentheses (balanced, e.g. '(22)' or '(32 + 3)')
    while core.startswith('(') and core.endswith(')'):
        inner = core[1:-1]
        if inner.count('(') == inner.count(')'):
            core = inner.strip()
        else:
            break

    # Sum of the form 'a + b' (both non-negative integers)
    sum_match = re.fullmatch(r'(\d+)\s*\+\s*(\d+)', core)
    if sum_match:
        return int(sum_match.group(1)) + int(sum_match.group(2))

    # Integer literal: digits with optional integer literal suffixes
    # (u/l/ul in any case and order)
    int_match = re.fullmatch(r'(\d+)\s*(?:[uUlL]+)?', core)
    if int_match:
        return int(int_match.group(1))

    return None


def _is_config_define(define_name, template):
    """Check whether a define belongs to a config category of the template.

    Rule 1 (priority): config-category defines from defines_structure.json
    (interface counts, ADC resolution, LED state, etc.) are never translated
    through the pin map — they are not pin numbers. The template lookup is
    the only no-heuristics source for this.
    """
    if not template:
        return False
    return define_name in template.get('config', {})


def apply_pin_map(defines, pin_map, template, env_name, board, report):
    """Translate define values through the g_ADigitalPinMap.

    Rules (updated RSR, 'Правила решения' 2.1–2.4):
      1. Config protection (priority): defines listed in the template's
         config lookup are never translated - they stay as is.
      2. Marker guard: if pin_map[index] == 255 (the 'pin not available'
         marker 0xff/NRFX_SPIM_PIN_NOT_USED), the value is NOT replaced,
         but the case is always reported as 'marker' (risk 4 PRD).
      3. Numeric core: strips '(...)' wrappers, integer literal suffixes,
         evaluates 'a + b' sums (see _parse_pin_value_core).
      4. Translation applies only when the define is not config-protected,
         the core is a non-negative integer and index < len(pin_map).
    The record form is preserved: '(22)' -> '(15)', '22' -> '15',
    '(32 + 3)' -> '(35)' (the wrapper is kept). Aliases are not expanded.

    Args:
        defines: Dict of define name -> value (mutated in place)
        pin_map: List of physical GPIO values (index = logical pin number),
                 or None if the variant has no map
        template: Template lookup dict from load_defines_template() (with
                  'pins'/'config' lookups), or None if no template is used
        env_name: Environment name (stored in report entries)
        board: Board name (stored in report entries)
        report: List for accumulating translation report entries (dicts with
                env_name/board/define/old/new/status)

    Returns:
        int: number of translated defines
    """
    if not pin_map:
        return 0

    translated = 0

    for define_name, define_value in defines.items():
        # Rule 1 (priority): config-category defines are never translated
        if _is_config_define(define_name, template):
            continue

        core = _parse_pin_value_core(define_value)

        if core is None:
            # Not a numeric value (names, true/false, FALLING, fractions,
            # negative values) - left as is, not reported
            continue

        if core >= len(pin_map):
            # Outside the map range - value is never changed. The entry is
            # accumulated but filtered out of the report unless it differs
            # (old == new entries are noise, see rule 4.2)
            report.append({
                'env_name': env_name,
                'board': board,
                'define': define_name,
                'old': define_value,
                'new': define_value,
                'status': 'out_of_range'
            })
            continue

        mapped_value = pin_map[core]

        # Rule 2 (marker guard): a mapped value of 255 is the 'pin not
        # available' marker (0xff/NRFX_SPIM_PIN_NOT_USED) - the value is
        # NOT replaced, but the case is always reported
        if mapped_value == 255:
            report.append({
                'env_name': env_name,
                'board': board,
                'define': define_name,
                'old': define_value,
                'new': define_value,
                'status': 'marker'
            })
            continue

        # Preserve the record form: keep parentheses if they were present
        wrapped = str(define_value).strip().startswith('(')
        defines[define_name] = f'({mapped_value})' if wrapped else str(mapped_value)
        translated += 1

        report.append({
            'env_name': env_name,
            'board': board,
            'define': define_name,
            'old': define_value,
            'new': defines[define_name],
            'status': 'translated'
        })

    return translated


def load_defines_template(template_file):
    """Load defines structure from JSON template file."""
    if not template_file:
        return None

    template_path = Path(template_file)
    if not template_path.exists():
        raise FileNotFoundError(f"Template file not found: {template_file}")

    with open(template_path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    # Build lookup dictionaries for fast searching
    # Structure: {define_name: (category_type, subcategory)}
    pin_lookup = {}
    config_lookup = {}

    all_defines = data.get('all_defines', {})

    # Process pins categories
    pins = all_defines.get('pins', {})
    for subcategory, define_list in pins.items():
        for define_name in define_list:
            pin_lookup[define_name] = subcategory

    # Process config categories
    config = all_defines.get('config', {})
    for subcategory, define_list in config.items():
        for define_name in define_list:
            config_lookup[define_name] = subcategory

    print(f"  Loaded {len(pin_lookup)} pin defines and {len(config_lookup)} config defines from template")

    return {
        'pins': pin_lookup,
        'config': config_lookup
    }


def categorize_with_template(define_name, define_value, template):
    """Categorize a define using template lookup.

    Returns ('pins', subcategory) or ('config', subcategory) or None.
    None means not found in template - should go to config/other.
    """
    if not template:
        return None  # No template - all to config/other

    # Try pin lookup first
    if define_name in template['pins']:
        return ('pins', template['pins'][define_name])

    # Try config lookup
    if define_name in template['config']:
        return ('config', template['config'][define_name])

    # Not found in template - goes to config/other
    return None


def generate_pinout_table(variants_dir, template=None, pinmap_report=None):
    """Generate the complete pinout table JSON structure.

    Args:
        variants_dir: Path to variants directory
        template: Optional template lookup dict from load_defines_template()
        pinmap_report: Optional list for accumulating pin map translation
                       report entries
    """

    print(f"\n{'='*60}")
    print("🔍 Analyzing platformio.ini environments...")
    print('='*60)

    # Pin map translation report entries (accumulated across all environments)
    if pinmap_report is None:
        pinmap_report = []

    # Find all environment sections from all platformio.ini files
    all_environments = find_all_environments(variants_dir)

    # Build cache of all sections for resolving extends
    all_sections_cache = {}
    for env_info in all_environments:
        all_sections_cache[env_info['env_name']] = env_info['section_data']

    # Also add base sections (like esp32s3_base) from all platformio.ini files
    # These are needed for resolving extends
    variants_path = Path(variants_dir)
    for platformio_file in variants_path.rglob("platformio.ini"):
        try:
            import configparser
            config = configparser.ConfigParser()
            config.read(platformio_file, encoding='utf-8')
            for section in config.sections():
                if not section.startswith('env:'):
                    # This is a base section (like esp32s3_base, inkhud, etc)
                    all_sections_cache[section] = dict(config.items(section))
        except Exception:
            pass

    # Structure: flat list with variant name as key
    result = {
        "metadata": {
            "total_variants": 0,
            "generated_date": datetime.now().isoformat(),
            "format_version": "2.0",
            "source_dir": str(variants_dir)
        },
        "variants": {}
    }

    # Store all variants flat - environment name as key
    all_variants = {}
    skipped_count = 0

    for env_info in all_environments:
        env_name = env_info['env_name']
        section_data = env_info['section_data']

        # Find variant.h path for this environment
        variant_dir = find_variant_path_for_env(env_name, section_data, variants_dir, all_sections_cache)

        if variant_dir is None:
            print(f"  ⚠️  Skipping {env_name}: no variant.h path found")
            skipped_count += 1
            continue

        variant_file = variant_dir / 'variant.h'
        if not variant_file.exists():
            print(f"  ⚠️  Skipping {env_name}: variant.h not found at {variant_dir}")
            skipped_count += 1
            continue

        # Extract family and board from variant.h path
        relative_path = variant_file.relative_to(variants_dir)
        parts = list(relative_path.parts)

        if len(parts) < 2:
            print(f"  ⚠️  Skipping {env_name}: invalid path structure")
            skipped_count += 1
            continue

        family = parts[0]
        board = '/'.join(parts[1:]).replace('/variant.h', '')

        # Look for pins_arduino.h in the same directory
        pins_arduino_file = variant_dir / 'pins_arduino.h'
        pins_arduino = None

        if pins_arduino_file.exists():
            pins_arduino = extract_pins_from_arduino(pins_arduino_file)

        # Read the g_ADigitalPinMap from variant.cpp (the Arduino framework
        # treats a pin define value as an index into this map)
        pin_map = extract_digital_pin_map(variant_dir / 'variant.cpp')

        # Extract defines
        defines = extract_defines_from_file(variant_file, pins_arduino=pins_arduino)

        # Translate numeric define values through the pin map (before
        # categorization; categories, define names and metadata are unchanged)
        translated_count = apply_pin_map(defines, pin_map, template,
                                         env_name, board, pinmap_report)

        if pin_map is not None:
            print(f"    🗺️  g_ADigitalPinMap: {len(pin_map)} entries, "
                  f"{translated_count} defines translated")

        # Separate pins (by category) from config (by category) and other
        pins = defaultdict(dict)
        config = defaultdict(dict)
        other = {}

        for define_name, define_value in defines.items():
            # Try template lookup first
            category_result = categorize_with_template(define_name, define_value, template)

            if category_result:
                # Found in template
                cat_type, cat_name = category_result
                if cat_type == 'pins':
                    pins[cat_name][define_name] = define_value
                else:  # config
                    config[cat_name][define_name] = define_value
            else:
                # Not found in template or no template - goes to other
                other[define_name] = define_value

        # Create variant entry
        variant_info = {
            "file": str(relative_path),
            "board": board,
            "family": family,
            "pins": dict(pins),
            "config": dict(config),
            "other": other
        }

        # Store with environment name as key (not directory name!)
        all_variants[env_name] = variant_info

        # Progress indicator
        total_pins = sum(len(cat_pins) for cat_pins in pins.values())
        total_config = sum(len(cat_cfg) for cat_cfg in config.values())
        total_other = len(other)
        print(f"  ✓ {env_name} ({family}/{board}): {total_pins} pins in {len(pins)} categories, {total_config} config in {len(config)} categories, {total_other} other")

    result["variants"] = all_variants
    result["metadata"]["total_variants"] = len(all_variants)
    result["metadata"]["skipped_no_variant"] = skipped_count

    # Calculate statistics
    families_in_variants = {}
    for var_name, var_info in all_variants.items():
        family = var_info['family']
        if family not in families_in_variants:
            families_in_variants[family] = {'total': 0}
        families_in_variants[family]['total'] += 1

    families_count = len(families_in_variants)
    print(f"\n{'='*60}")
    print(f"📊 Statistics:")
    print(f"  Total environments processed: {len(all_environments)}")
    print(f"  Successfully generated: {result['metadata']['total_variants']}")
    print(f"  Skipped (no variant.h): {skipped_count}")
    print(f"  MCU families: {families_count}")
    for family, stats in sorted(families_in_variants.items()):
        print(f"    {family}: {stats['total']} variants")

    # Pin map translation report block (human-readable, in stdout).
    # No-op entries (old == new) are filtered out; marker positions are
    # always shown.
    print(f"\n{'='*60}")
    print("🗺️  Pin map translation report:")
    visible_entries = [e for e in pinmap_report if _is_significant_pinmap_entry(e)]
    if visible_entries:
        for entry in visible_entries:
            print(f"  {_pinmap_entry_line(entry)}")
    else:
        print("  (no defines were translated through the pin map)")
    print('='*60)

    return result


def save_results(data, output_file="pinout_table.json"):
    """Save the generated pinout table to JSON file."""

    output_path = Path(output_file)

    with open(output_path, 'w') as f:
        json.dump(data, f, indent=2)

    file_size = output_path.stat().st_size / 1024  # Size in KB
    print(f"\n✅ Generated: {output_path} ({file_size:.1f} KB)")

    return output_path


# Human-readable status text for the pin map translation report
# (shared by the stdout block and the report file)
_PINMAP_STATUS_TEXT = {
    'translated': 'translated',
    'out_of_range': 'out of range',
    'marker': 'marker position',
}


def _pinmap_entry_line(entry):
    """Format a pin map translation report entry as a text line."""
    status_text = _PINMAP_STATUS_TEXT.get(entry['status'], entry['status'])
    return (f"{entry['env_name']} ({entry['board']}): "
            f"{entry['define']} {entry['old']} -> {entry['new']} [{status_text}]")


def _is_significant_pinmap_entry(entry):
    """Decide whether a report entry is shown in the report.

    Noise is filtered out (rule 4.2): no-op translations on identity maps
    are not shown. Marker positions and out-of-range values are always
    shown, even when old == new (PRD risk 2: values outside the map range
    and marker hits must not pass silently).
    """
    if entry['status'] in ('marker', 'out_of_range'):
        return True
    return entry['old'] != entry['new']


def save_pinmap_report(report_entries, report_path):
    """Save the pin map translation report to a text file.

    No-op translations are filtered out; marker positions and out-of-range
    values are always included.

    Args:
        report_entries: List of report entry dicts (env_name/board/define/
                        old/new/status) from generate_pinout_table()
        report_path: Path to the report text file
    """
    report_file = Path(report_path)

    lines = [
        "Pin map translation report (g_ADigitalPinMap)",
        f"Generated: {datetime.now().isoformat()}",
        "",
    ]

    visible_entries = [e for e in report_entries if _is_significant_pinmap_entry(e)]
    if visible_entries:
        for entry in visible_entries:
            lines.append(_pinmap_entry_line(entry))
    else:
        lines.append("(no defines were translated through the pin map)")

    with open(report_file, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')

    print(f"🗺️  Pin map translation report: {report_file}")


def main():
    """Main entry point."""

    # Parse arguments
    parser = argparse.ArgumentParser(
        description='Generate pinout_table.json from variant.h files',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python3 %(prog)s /path/to/meshtastic/variants
  python3 %(prog)s -t defines_structure.json /path/to/meshtastic/variants
  python3 %(prog)s -t template.json ./variants output.json
        """
    )
    parser.add_argument('-t', '--template', type=str, default=None,
                        help='JSON file with defines structure (template)')
    parser.add_argument('--pinmap-report', type=str, default=None,
                        help='Path to the pin map translation report file '
                             '(default: <output_file>.pinmap_report.txt)')
    parser.add_argument('variants_dir', type=str, nargs='?',
                        default='./variants',
                        help='Path to variants directory (default: ./variants)')
    parser.add_argument('output_file', type=str, nargs='?',
                        default='pinout_table.json',
                        help='Output JSON file (default: pinout_table.json)')

    args = parser.parse_args()

    template_file = args.template
    variants_dir = args.variants_dir
    output_file = args.output_file
    pinmap_report_file = args.pinmap_report or f"{output_file}.pinmap_report.txt"

    # Load template if provided
    template = None
    if template_file:
        print(f"📋 Loading template from: {template_file}")
        try:
            template = load_defines_template(template_file)
        except FileNotFoundError as e:
            print(f"\n❌ Error: {e}")
            sys.exit(1)
        except json.JSONDecodeError as e:
            print(f"\n❌ Error parsing template JSON: {e}")
            sys.exit(1)
    else:
        print("⚠️  No template provided (-t flag). All defines will be categorized as 'other'.")
        print("⚠️  Config protection is DISABLED without a template: config-style constants "
              "(e.g. interface counts) may be translated through the pin map.")

    print(f"""
╔══════════════════════════════════════════════════════════════╗
║           Meshtastic Pinout Table Generator                  ║
╠══════════════════════════════════════════════════════════════╣
║  Source: {variants_dir:<50} ║
║  Output: {output_file:<50} ║
║  Template: {template_file or 'None':<49} ║
╚══════════════════════════════════════════════════════════════╝
    """)

    try:
        # Generate pinout table (collecting pin map translation report)
        pinmap_report = []
        data = generate_pinout_table(variants_dir, template=template,
                                     pinmap_report=pinmap_report)

        # Save to file
        save_results(data, output_file)

        # Save the pin map translation report next to the output file
        save_pinmap_report(pinmap_report, pinmap_report_file)

        print(f"\n🎉 Done! You can now use the JSON file:")
        print(f"   jq '.variants.\"tbeam_v07\"' {output_file}")
        print(f"   jq '.variants | keys' {output_file}")
        print(f"   jq '.variants.\"nrf52_promicro_diy_tcxo_ru\"' {output_file}")

    except FileNotFoundError as e:
        print(f"\n❌ Error: {e}")
        print(f"\nUsage: python3 {sys.argv[0]} [-t template.json] <variants_directory> [output_file]")
        print(f"Example: python3 {sys.argv[0]} -t defines_structure.json ./variants pinout_table.json")
        sys.exit(1)
    except Exception as e:
        print(f"\n❌ Unexpected error: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()
