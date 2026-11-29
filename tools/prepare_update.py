"""Prepare the refactor source, external runtime, synchronized rules and catalog."""
from pathlib import Path
import argparse
import json
import shutil
import sys

ROOT=Path(__file__).resolve().parents[1]
SRC=ROOT/'GuildMaster-Godot-src';SERVER=ROOT/'guild-server'
LOCAL_RULE_FILES = ('guild_session.py', 'guild_lossless_art.py', 'local_bridge.py')
RULE_DATA_FILES = ('guild_asset_manifest.json', 'guild_card_layouts.json')
RULE_DATA_DIRS = ('content',)
DISPLAY_FIELDS = ('portrait', 'name')


def sync_rules():
    """Use the server sources for the offline runtime."""
    rules_dir = SRC / 'rules'
    rules_dir.mkdir(parents=True, exist_ok=True)
    sources = [*SERVER.glob('*.py'), *(SERVER / name for name in RULE_DATA_FILES)]
    for name in LOCAL_RULE_FILES:
        local = rules_dir / name
        if not local.is_file():
            raise RuntimeError(f'Missing client-only rule file: {local}')
        sources.append(local)
    for source in sources:
        contents = source.read_bytes()
        destination = rules_dir / source.name
        if destination != source and (
                not destination.is_file() or destination.read_bytes() != contents):
            shutil.copy2(source, destination)
        if destination.read_bytes() != contents:
            raise RuntimeError(f'Rule file is out of sync: {destination}')
    for name in RULE_DATA_DIRS:
        destination = rules_dir / name
        if destination.exists():
            shutil.rmtree(destination)
        shutil.copytree(SERVER / name, destination)
    stale = rules_dir / 'guild_content.json'
    if stale.is_file():
        stale.unlink()
    expected = {source.name for source in sources if source.suffix == '.py'}
    for stale in rules_dir.glob('guild_*.py'):
        if stale.name not in expected:
            stale.unlink()


def _relocate_art(path):
    """Move an old art path to its new category without changing atlas keys."""
    if not isinstance(path, str):
        return path
    if path.startswith('images/new_art/'):
        name = path.rsplit('/', 1)[1]
        stem = name.split('.')[0]
        try:
            number = int(stem)
        except ValueError:
            return path
        if 841600 <= number < 841700 or 843400 <= number < 843500 or 847500 <= number < 847600:
            return 'character_cards/' + name
        if 845600 <= number < 845700:
            return 'royal_cards/' + name
        return 'event_cards/' + name
    if path.startswith('images/tts/'):
        name = path.rsplit('/', 1)[1]
        stem = name.split('.')[0]
        if name == 'packquest.webp':
            return 'quests/' + name
        if name in ('packxg.webp', 'packxg2.webp'):
            return 'prologues/' + name
        if stem in {'063','068','069','070','071','072','073','074','075','076',
                   '077','078','079','080','081','082','083','087','088','240','258'}:
            return 'tiles/' + name
        if stem in {'216','217'}:
            return 'royal_cards/' + name
        if stem.isdigit() and 147 <= int(stem) <= 166:
            return 'character_cards/' + name
        return 'event_cards/' + name
    if path.startswith('images/piece_png/'):
        return 'tiles/' + path.rsplit('/', 1)[1]
    if path.startswith('images/characters/'):
        return 'character_portraits/' + path.rsplit('/', 1)[1]
    if path.startswith('supplied/'):
        return 'character_cards/' + path.rsplit('/', 1)[1]
    return path


def sync_catalog():
    """Generate client rule fields, retaining artwork mappings and display names."""
    sys.path.insert(0, str(SERVER))
    import guild_content as content
    from guild_modes import DEFAULT_OPTIONS, OPTION_LABELS

    path = SRC / 'data/catalog.json'
    previous = path.read_bytes()
    catalog = json.loads(previous)
    old_catalog = json.loads(previous)
    old_atlas = old_catalog.get('atlas', {})

    atlas = {}
    for key, value in old_atlas.items():
        item = dict(value)
        item['path'] = _relocate_art(item.get('path', ''))
        atlas[key] = item
    for key, value in content.ATLAS.items():
        item = dict(value)
        item['path'] = _relocate_art(item.get('path', ''))
        atlas[key] = item
    catalog['atlas'] = atlas

    for section in ('heroes', 'cards', 'achievements', 'tiles', 'potions', 'prologues', 'quests'):
        old = old_catalog[section]
        definitions = getattr(content, section.upper())
        catalog[section] = {}
        for key, definition in definitions.items():
            key = str(key)
            old_entry = old.get(key, {})
            entry = dict(definition)
            for field in DISPLAY_FIELDS:
                if field in old_entry:
                    entry[field] = old_entry[field]
            if section in ('cards', 'achievements'):
                source = old_entry.get('source') or definition.get('source', '')
                if source in old_atlas:
                    entry['source'] = source
                else:
                    entry['source'] = _relocate_art(source)
                entry['image_path'] = entry['source']
            elif section == 'heroes':
                source = old_entry.get('source')
                if isinstance(source, list):
                    entry['source'] = [_relocate_art(value) for value in source]
            elif section == 'tiles':
                source = old_entry.get('source') or definition.get('source', '')
                entry['source'] = _relocate_art(source)
                entry['image_path'] = entry['source']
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
            old_print = old_catalog.get('card_prints', {}).get(mode, {}).get(key, {})
            source = old_print.get('source')
            if not source or (source not in old_atlas and not source.startswith(('event_cards/', 'royal_cards/', 'character_cards/', 'tiles/'))):
                source = original.get('face_variants', {}).get(face, definition['source'])
                source = _relocate_art(source)
            catalog['card_prints'][mode][key] = dict(
                definition, name=original['name'], source=source, image_path=source,
                ui_summary=content.card_summary(definition))
    catalog['characters'] = content.CHARACTERS
    catalog['option_labels'] = OPTION_LABELS
    catalog['defaults'] = DEFAULT_OPTIONS
    catalog['quest_board'] = content.QUEST_BOARD
    catalog['hero_gallery'] = content.HERO_GALLERY
    catalog['tile_gallery'] = content.TILE_GALLERY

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
    previous = ROOT.parent / '.godot-client'
    for name in ('python.exe', 'pythonw.exe', 'python313.zip'):
        destination = SRC / 'runtime' / name
        if not destination.exists():
            source = previous / 'runtime' / name
            if source.is_file():
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
    if not (SRC / 'main.tscn').exists():
        source = previous / 'main.tscn'
        if source.is_file():
            shutil.copy2(source, SRC / 'main.tscn')
    portraits = json.loads((SRC / 'data/portraits.json').read_text('utf8'))['sources']
    for source in set(portraits.values()):
        if not source.startswith('character_portraits/'):
            continue
        relative = Path(source)
        destination = (SRC / 'art' / relative).resolve()
        destination.relative_to((SRC / 'art').resolve())
        if not destination.is_file():
            raise RuntimeError('Missing character portrait: ' + source)
    print('Prepared', hero_count, 'hero prints in', character_count, 'character groups.')


if __name__ == '__main__':
    main()

