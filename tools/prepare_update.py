"""Prepare the refactor source, external runtime, synchronized rules and catalog."""
from pathlib import Path
import argparse
import json
import shutil
import sys

ROOT=Path(__file__).resolve().parents[1]
SRC=ROOT/'GuildMaster-Godot-src';PACK=ROOT/'GuildMaster-Godot';SERVER=ROOT/'guild-server'
LOCAL_RULE_FILES = ('guild_session.py', 'guild_lossless_art.py', 'local_bridge.py')
RULE_DATA_FILES = ('guild_asset_manifest.json', 'guild_card_layouts.json')
RULE_DATA_DIRS = ('content',)
DISPLAY_FIELDS = ('source', 'portrait', 'image_path', 'face_variants', 'name')


def sync_rules():
    """Use the server sources for both offline runtimes."""
    sources = [*SERVER.glob('*.py'), *(SERVER / name for name in RULE_DATA_FILES)]
    for name in LOCAL_RULE_FILES:
        packaged = PACK / 'rules' / name
        sources.append(packaged if packaged.is_file() else SRC / 'rules' / name)
    for source in sources:
        contents = source.read_bytes()
        for rules in (PACK / 'rules', SRC / 'rules'):
            rules.mkdir(exist_ok=True)
            destination = rules / source.name
            if destination != source and (
                    not destination.is_file() or destination.read_bytes() != contents):
                shutil.copy2(source, destination)
            if destination.read_bytes() != contents:
                raise RuntimeError(f'Rule file is out of sync: {destination}')
    for name in RULE_DATA_DIRS:
        source_dir = SERVER / name
        for rules in (PACK / 'rules', SRC / 'rules'):
            destination = rules / name
            if destination.exists():
                shutil.rmtree(destination)
            shutil.copytree(source_dir, destination)
    for rules in (PACK / 'rules', SRC / 'rules'):
        stale = rules / 'guild_content.json'
        if stale.is_file():
            stale.unlink()
    expected = {source.name for source in sources if source.suffix == '.py'}
    for rules in (PACK / 'rules', SRC / 'rules'):
        for stale in rules.glob('guild_*.py'):
            if stale.name not in expected:
                stale.unlink()

def sync_catalog():
    """Generate client rule fields, retaining artwork mappings and display names."""
    sys.path.insert(0, str(SERVER))
    import guild_content as content

    path = SRC / 'data/catalog.json'
    previous = path.read_bytes()
    catalog = json.loads(previous)

    for section in ('heroes', 'cards', 'achievements', 'tiles', 'potions', 'prologues', 'quests'):
        old = catalog[section]
        definitions = getattr(content, section.upper())
        catalog[section] = {}
        for key, definition in definitions.items():
            key = str(key)
            display = {field: old[key][field] for field in DISPLAY_FIELDS if field in old.get(key, {})}
            entry = dict(definition, **display)
            if section == 'cards':
                entry['ui_summary'] = content.card_summary(definition)
            catalog[section][key] = entry

    catalog['card_prints'] = {}
    for mode, prints in content.CARD_PRINTS.items():
        catalog['card_prints'][mode] = {}
        for key, definition in prints.items():
            key = str(key)
            original = catalog['cards'][key]
            face = 'variable_labyrinth' if mode == 'labyrinth_events' else mode
            source = original.get('face_variants', {}).get(face, definition['source'])
            catalog['card_prints'][mode][key] = dict(
                definition, name=original['name'], source=source, image_path=source,
                ui_summary=content.card_summary(definition))
    catalog['characters'] = content.CHARACTERS
    catalog['quest_board'] = content.QUEST_BOARD

    newline = '\r\n' if b'\r\n' in previous else '\n'
    data = (json.dumps(catalog, ensure_ascii=False, indent=2) + '\n').replace('\n', newline).encode('utf-8')
    if data != previous:
        path.write_bytes(data)
    return len(content.HEROES), len(content.CHARACTERS)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rules-only', action='store_true')
    args = parser.parse_args()
    sync_rules()
    hero_count, character_count = sync_catalog()
    if args.rules_only:
        return
    previous=ROOT.parent/'.godot-client'
    for name in ('python.exe','pythonw.exe','python313.zip'):
        destination=PACK/'runtime'/name
        if not destination.exists():shutil.copy2(previous/'runtime'/name,destination)
    if not (SRC/'main.tscn').exists():shutil.copy2(previous/'main.tscn',SRC/'main.tscn')
    for folder in ('art','runtime'):
        if not (SRC/folder).exists():shutil.copytree(PACK/folder,SRC/folder)
    # The art directory may already exist from an earlier build. Synchronize the
    # character illustrations the source tree loads for editor test runs.
    portraits=json.loads((SRC/'data/portraits.json').read_text('utf8'))['sources']
    for source in set(portraits.values()):
        if not source.startswith('images/characters/'):continue
        relative=Path(source.removeprefix('images/'))
        original=(PACK/'art'/relative).resolve();original.relative_to((PACK/'art').resolve())
        destination=(SRC/'art'/relative).resolve();destination.relative_to((SRC/'art').resolve())
        if not original.is_file():raise RuntimeError('Missing character portrait: '+source)
        destination.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(original,destination)
    print('Prepared', hero_count, 'hero prints in', character_count, 'character groups.')

if __name__=='__main__':main()
