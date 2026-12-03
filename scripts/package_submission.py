#!/usr/bin/env python3
"""
package_submission.py

Validates and packages a competition submission directory into submission.zip
adhering strictly to Google ADK Agent Config and swegemma harness specifications.

Enforced constraints:
1. Root configuration: exactly one root file ('agent.yaml', 'agent.yml', 'root_agent.yaml', or 'root_agent.yml').
2. Allowed file extensions: .yaml, .yml, .md, .txt, .py, .json, .safetensors.
3. Security: No symlinks, no directory traversal ('..'), no null bytes.
4. Total unpacked size: < 3 GiB (3,221,225,472 bytes).
5. Single base model rule: all declared agents must share at most one unique base model.
6. Validation of !include references.
"""

import argparse
import os
import sys
import zipfile
import re
from pathlib import Path
import yaml

MAX_TOTAL_SIZE_BYTES = 3_221_225_472  # 3 GiB
ALLOWED_EXTENSIONS = {'.yaml', '.yml', '.md', '.txt', '.py', '.json', '.safetensors'}
ROOT_CONFIG_NAMES = {'agent.yaml', 'agent.yml', 'root_agent.yaml', 'root_agent.yml'}

class YamlIncludeLoader(yaml.SafeLoader):
    """Safe YAML loader that recognizes the !include tag."""
    pass

def include_constructor(loader, node):
    return f"!include {node.value}"

YamlIncludeLoader.add_constructor('!include', include_constructor)


def validate_submission_directory(agent_dir: Path) -> tuple[bool, list[str]]:
    """Validates the submission directory against all competition requirements."""
    errors = []
    agent_dir = agent_dir.resolve()

    if not agent_dir.is_dir():
        return False, [f"Directory not found: {agent_dir}"]

    # 1. Check Root Config
    root_configs = [f for f in agent_dir.iterdir() if f.is_file() and f.name in ROOT_CONFIG_NAMES]
    if len(root_configs) == 0:
        errors.append(f"Missing root configuration file. Expected one of: {', '.join(sorted(ROOT_CONFIG_NAMES))}")
        root_config = None
    elif len(root_configs) > 1:
        errors.append(f"Multiple root configuration files found: {[f.name for f in root_configs]}. Exactly one required.")
        root_config = root_configs[0]
    else:
        root_config = root_configs[0]

    # 2. Check all files, extensions, symlinks, traversals, and total size
    total_size = 0
    file_count = 0
    models_declared = set()

    for root, dirs, files in os.walk(agent_dir):
        # Symlink check in directories
        for d in dirs:
            dir_path = Path(root) / d
            if dir_path.is_symlink():
                errors.append(f"Forbidden symlink directory detected: {dir_path.relative_to(agent_dir)}")

        for file in files:
            file_path = Path(root) / file
            rel_path = file_path.relative_to(agent_dir)

            if file_path.is_symlink():
                errors.append(f"Forbidden symlink detected: {rel_path}")
                continue

            # Check filename / path security
            if '\0' in str(rel_path) or '..' in rel_path.parts:
                errors.append(f"Invalid path traversal or null byte: {rel_path}")

            ext = file_path.suffix.lower()
            if ext not in ALLOWED_EXTENSIONS:
                errors.append(f"Disallowed file extension '{ext}' on {rel_path}. Allowed: {sorted(ALLOWED_EXTENSIONS)}")

            size = file_path.stat().st_size
            total_size += size
            file_count += 1

            # Check YAML files for model declarations & !include validation
            if ext in {'.yaml', '.yml'}:
                try:
                    with open(file_path, 'r', encoding='utf-8') as yf:
                        content = yf.read()
                        
                        # Validate !include references
                        for m in re.finditer(r'!include\s+([^\s\n]+)', content):
                            inc_target = m.group(1).strip('"\'')
                            if '\0' in inc_target:
                                errors.append(f"Null byte in !include '{inc_target}' in {rel_path}")
                                continue
                            
                            target_path = (file_path.parent / inc_target).resolve()
                            try:
                                target_path.relative_to(agent_dir)
                            except ValueError:
                                errors.append(f"Forbidden path traversal: !include '{inc_target}' in {rel_path} escapes submission root")
                                continue

                            if not target_path.exists():
                                errors.append(f"!include target does not exist: '{inc_target}' referenced in {rel_path}")

                        # Parse YAML to check models
                        parsed = yaml.load(content, Loader=YamlIncludeLoader)
                        if isinstance(parsed, dict) and 'model' in parsed:
                            m_val = str(parsed['model']).strip()
                            # Strip common prefixes as harness does
                            for prefix in ['openai/', 'google/', 'hosted_vllm/', 'custom/']:
                                if m_val.startswith(prefix):
                                    m_val = m_val[len(prefix):]
                            models_declared.add(m_val)
                except Exception as e:
                    errors.append(f"Error parsing YAML in {rel_path}: {e}")

    # 3. Check Total Size
    if total_size >= MAX_TOTAL_SIZE_BYTES:
        errors.append(f"Total unpacked submission size {total_size / (1024**3):.2f} GiB exceeds limit of 3.0 GiB ({MAX_TOTAL_SIZE_BYTES} bytes)")

    # 4. Check Single Model Rule
    if len(models_declared) > 1:
        errors.append(f"Violation of Single Base Model Rule: Found {len(models_declared)} distinct models {models_declared}. Exactly one unique model must be declared.")

    return (len(errors) == 0), errors


def create_submission_zip(agent_dir: Path, output_zip: Path):
    """Packs the agent_dir into a zip archive with files at the archive root."""
    agent_dir = agent_dir.resolve()
    output_zip = output_zip.resolve()

    with zipfile.ZipFile(output_zip, 'w', zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(agent_dir):
            for file in files:
                file_path = Path(root) / file
                arcname = file_path.relative_to(agent_dir)
                zf.write(file_path, arcname)

    print(f"Archive created successfully: {output_zip} ({output_zip.stat().st_size / 1024:.1f} KB)")


def main():
    parser = argparse.ArgumentParser(description="Package and validate Gemma 4 Developer Agent submission.")
    parser.add_argument("--agent-dir", type=str, default="sample_submission", help="Path to submission directory (default: sample_submission)")
    parser.add_argument("--output", type=str, default="submission.zip", help="Path to output zip file (default: submission.zip)")
    parser.add_argument("--validate-only", action="store_true", help="Only validate without packaging")

    args = parser.parse_args()
    agent_dir = Path(args.agent_dir)
    output_zip = Path(args.output)

    print(f"--> Validating submission directory: {agent_dir}")
    valid, errors = validate_submission_directory(agent_dir)

    if not valid:
        print("\n[VALIDATION FAILED]")
        for err in errors:
            print(f"  ❌ {err}")
        sys.exit(1)

    print("  ✅ All validation checks passed!")
    
    if args.validate_only:
        print("\nValidation completed successfully (--validate-only).")
        return

    print(f"\n--> Packaging submission into {output_zip}...")
    create_submission_zip(agent_dir, output_zip)

    # Verify root file inside zip
    with zipfile.ZipFile(output_zip, 'r') as zf:
        names = zf.namelist()
        root_configs_in_zip = [n for n in names if n in ROOT_CONFIG_NAMES]
        print(f"  Root configuration in zip: {root_configs_in_zip}")
        print(f"  Total files in zip: {len(names)}")
        print("\nReady for Kaggle submission!")


if __name__ == "__main__":
    main()
