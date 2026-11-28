"""Load the shared card and component definitions used by the rules engine."""

import json
from copy import deepcopy
from pathlib import Path


def _read_config(path):
    path = Path(path)
    if not path.is_absolute():
        path = Path(__file__).parent / path
    return json.loads(path.read_text(encoding='utf-8-sig'))


def _load_content():
    """Merge the content modules listed by content/manifest.json."""
    content_dir = Path(__file__).with_name('content')
    manifest = _read_config(content_dir / 'manifest.json')
    merged = {}
    for filename in manifest['modules']:
        module = _read_config(content_dir / filename)
        duplicate = set(merged) & set(module)
        if duplicate:
            raise ValueError('Duplicate content keys in %s: %s' % (filename, sorted(duplicate)))
        merged.update(module)
    return merged


_CONTENT = _load_content()

CARDS = {int(key): card for key, card in _CONTENT['cards'].items()}
CARD_PRINTS = {mode: {int(key): card for key, card in prints.items()}
               for mode, prints in _CONTENT['card_prints'].items()}


def _mode_key(options):
    options = options or {}
    return (bool(options.get('solo')), bool(options.get('labyrinth_events')))


def _build_card_tables():
    tables = {}
    for solo, labyrinth in ((False, False), (True, False), (False, True), (True, True)):
        table = dict(CARDS)
        if solo:
            table.update(CARD_PRINTS.get('solo', {}))
        if labyrinth:
            table.update(CARD_PRINTS.get('labyrinth_events', {}))
        tables[(solo, labyrinth)] = table
    return tables


CARD_TABLES = _build_card_tables()


def cards_for_mode(cards, options):
    """Return one complete, isolated card table for the selected match mode."""
    table = CARD_TABLES[_mode_key(options)]
    return {key: deepcopy(table[key]) for key in cards}


def printed_variant(card, mode):
    """Return the configured alternate print used by card artwork lookup."""
    return CARD_PRINTS.get(mode, {}).get(card.get('id'), {})
ACHIEVEMENTS = _CONTENT['achievements']
HERO_ARCHIVE = _CONTENT['heroes']
HEROES = {key: hero for key, hero in HERO_ARCHIVE.items() if not hero.get('archived_print')}
CHARACTERS = _CONTENT['characters']
QUESTS = {int(key): quest for key, quest in _CONTENT['quests'].items()}
PROLOGUES = {int(key): story for key, story in _CONTENT['prologues'].items()}
QUEST_BOARD = _CONTENT['quest_board']
TILES = _CONTENT['tiles']
POTIONS = _CONTENT['potions']
HERO_GALLERY = {int(key): hero for key, hero in _CONTENT['hero_gallery'].items()}
TILE_GALLERY = {int(key): tile for key, tile in _CONTENT['tile_gallery'].items()}
ATLAS = {key: dict(entry, box=tuple(entry['box'])) for key, entry in _CONTENT['atlas'].items()}
NEW_ART_IDS = tuple(_CONTENT['new_art_ids'])
DLC_FEATURES = _CONTENT['dlc_features']
DLC_CARD_IDS = {key: tuple(sorted(cid for cid, card in CARDS.items() if key in card.get('requires_dlc', ())))
                for key in DLC_FEATURES}

CARD_GALLERY = {key: dict(card, category='project') for key, card in CARDS.items()
                if key not in _CONTENT['gallery_excluded_cards']}
CARD_GALLERY.update({
    card['image']: dict(card, id=card['image'], category='achievement', achievement_id=key,
                        unavailable_reason='王权卡独立牌堆，不加入事件卡牌库。')
    for key, card in ACHIEVEMENTS.items() if key.startswith('royal')
})
ALL_CARDS = GALLERY = CARD_GALLERY
CARD_COUNT = len(CARD_GALLERY)
PLAYABLE_CARD_IDS = tuple(sorted(key for key, card in CARDS.items() if card['available'] and not card.get('special')))
HERO_VARIANT_LABELS = {'white': '白版', 'black': '黑版'}

_ASSETS = _read_config('guild_asset_manifest.json')


def asset(number):
    return _ASSETS[str(number)]['path']


CARD_STEP_SCHEMA = 2
_LEGACY_CARD_STEP_OPS = {
    'discount_by_production', 'refresh_actions', 'explore_discount', 'draw_play_free', 'draw_use_effect',
    'draw_to_three', 'all_tags_gold', 'attach_tile_to_hero', 'sacrifice_tile_play',
    'play_discount_by_tiles', 'play_extra_gold', 'build_tag_discount', 'story_library',
    'gain_by_untagged', 'gain_strength_by_region', 'gain_gold_by_tags',
    'refresh_ability_then', 'explore_printed', 'recall_tile', 'claim_blank_tile',
    'build_region', 'attach_tile_bonus', 'draw_keep', 'play_facedown_discount',
    'develop_with_civ_cost', 'finish_attached', 'explore_swap',
}
_LEGACY_OP_ALIASES = {
    'siren_discount': 'discount_by_production',
    'ruby_explore': 'explore_discount',
    'melissa_reveal_play': 'draw_play_free',
    'pen_reveal_use': 'draw_use_effect',
    'hero_attach_tile': 'attach_tile_to_hero',
    'hero_sacrifice_play': 'sacrifice_tile_play',
    'hero_tile_discount_play': 'play_discount_by_tiles',
    'vee_build': 'build_tag_discount',
    'screenshot_sif_income': 'gain_by_untagged',
    'screenshot_frida_strength': 'gain_strength_by_region',
    'screenshot_tag_money': 'gain_gold_by_tags',
    'screenshot_bell_extra': 'refresh_ability_then',
    'screenshot_explore': 'explore_printed',
    'screenshot_recall': 'recall_tile',
    'screenshot_sif_blank': 'claim_blank_tile',
    'screenshot_build': 'build_region',
    'screenshot_attach': 'attach_tile_bonus',
    'screenshot_horn_start': 'draw_keep',
    'screenshot_horn_flip': 'play_facedown_discount',
    'screenshot_lazy_develop': 'develop_with_civ_cost',
    'screenshot_lazy_finish': 'finish_attached',
    'chris_explore_swap': 'explore_swap',
}


def upgrade_saved_card_steps(state, cards):
    """Supply parameters for in-flight card effects saved before they were configurable."""
    def steps(value):
        if isinstance(value, dict):
            op = value.get('op')
            if isinstance(op, str) and op in _LEGACY_OP_ALIASES:
                value['op'] = _LEGACY_OP_ALIASES[op]
                op = value['op']
            if isinstance(op, str) and op in _LEGACY_CARD_STEP_OPS:
                yield value
            for member in list(value.values()):
                yield from steps(member)
        elif isinstance(value, (list, tuple)):
            for member in value:
                yield from steps(member)

    saved = list(steps((state.get('effects'), state.get('pending'),
                        [p.get('_print_explore') for p in state['players']])))
    if not saved:
        return
    templates = {}
    for step in steps((cards, HEROES, PROLOGUES, ACHIEVEMENTS)):
        templates.setdefault(step['op'], []).append(step)
    for step in saved:
        matches = templates.get(step['op'], ())
        if matches:
            template = max(matches, key=lambda candidate: len(step.keys() & candidate.keys()))
            for key in template.keys() - step.keys():
                step[key] = deepcopy(template[key])


RESOURCE_NAMES = {
    'gold': '金币', 'strength': '力量', 'pot': '药水',
    'gold_pro': '金币产能', 'str_pro': '力量产能', 'pot_pro': '药水产能',
    'civ': '文明', 'point': '声望', 'draw': '抽牌', 'affection': '好感度',
    'wisdom': '睿智', 'flash': '一闪',
}
STARTING_RESOURCE_KEYS = ('gold', 'strength', 'pot', 'gold_pro', 'str_pro', 'pot_pro')


def starting_resources(hero_id):
    """One audited source for local, solo and network starting allocations."""
    hero = HEROES[hero_id]
    values = {key: hero.get(key, 0) for key in STARTING_RESOURCE_KEYS}
    if any(type(value) is not int or value < 0 for value in values.values()):
        raise ValueError('看板娘的开局资源数据不正确：%s' % hero_id)
    return values


TAG_NAMES = {'civ': '生活', 'scrap': '零件', 'gold': '商业', 'character': '人物'}


def hero_selection(character, variant):
    """Resolve a two-stage selection on the server, never trust a UI label."""
    if not isinstance(character, str) or not isinstance(variant, str):
        raise ValueError('请选择有效的角色与黑白版本。')
    hero = CHARACTERS.get(character, {}).get('variants', {}).get(variant)
    if hero not in HEROES or not HEROES[hero].get('available', False):
        raise ValueError('这个角色版本尚不可选择。')
    return hero


def selectable_hero(hero):
    if not isinstance(hero, str) or hero not in HEROES or not HEROES[hero].get('available', False):
        raise ValueError('请选择有效的角色版本。')
    return hero

def _resolve(card_or_id):
    if isinstance(card_or_id, dict):
        return card_or_id
    try:
        number = int(card_or_id)
        # Playable event rules are authoritative; the gallery also contains
        # separate achievement scans whose ids must retain their own entries.
        return CARDS.get(number, CARD_GALLERY.get(number, {}))
    except (TypeError, ValueError):
        return {}


def requirement_summary(card_or_id):
    """Chinese prerequisite/cost text, with no Ren'Py or HTML markup."""
    card = _resolve(card_or_id)
    if not card:
        return '未知卡牌'
    if not card.get('verified', False):
        return '条件尚未核验；请查看原始扫描'
    req = card.get('requirements', {})
    parts = ['%s标记至少%s' % (TAG_NAMES.get(tag, tag), count)
             for tag, count in req.get('tags', {}).items() if count]
    for key, label in [('heart', '好感度'), ('pieces', '持有迷宫板块'),
                       ('civ', '文明'), ('bases', '据点'), ('cards', '已打出事件卡'),
                       ('holes','深渊洞穴'), ('untagged','无标记正面事件'), ('controlled','控制区域')]:
        if req.get(key):
            parts.append('%s至少%s' % (label, req[key]))
    if req.get('any'):
        options = []
        for option in req['any']:
            options.append(requirement_summary(dict(verified=True,requirements=option)))
        parts.append('满足其一：' + '或'.join(options))
    for key, amount in card.get('costs', {}).items():
        parts.append('另须支付%s%s' % (amount, RESOURCE_NAMES.get(key, key)))
    if card.get('consume_piece'):
        parts.append('另须支付%s块迷宫板块' % card['consume_piece'])
    if card.get('gold_pro', 0) < 0:
        parts.append('金币产能减少%s' % -card['gold_pro'])
    if not parts and card.get('requirement'):
        return card.get('description', '见扫描原卡')
    return '；'.join(parts) or '无前置条件'


def _effect_summary(effect):
    parts = []
    for key, label in RESOURCE_NAMES.items():
        value = effect.get(key, 0)
        if value:
            parts.append('%s%+d' % (label, value))
    for rule in effect.get('scaled', []):
        text = '每%s%s获得%s%s' % (rule.get('per',1), _stat_label(rule['stat']), rule.get('multiplier', 1),
                                    RESOURCE_NAMES.get(rule['resource'], rule['resource']))
        if 'cap' in rule or 'max' in rule:
            text += '（最多%s）' % rule.get('max',rule.get('cap'))
        if 'solo_max' in rule:
            text += '（单人最多%s）' % rule['solo_max']
        if rule.get('offset'):
            text += '，再%+d'%rule['offset']
        parts.append(text)
    return '、'.join(parts)


def _stat_label(stat):
    if stat.startswith('tag:'):
        return TAG_NAMES.get(stat[4:], stat[4:]) + '标记'
    return {'extra_cost_cards':'已打出且有额外费用的正面事件', 'tiles': '持有迷宫板块', 'pieces': '持有迷宫板块',
            'strength_payment_cards': '张带战力支付图标的正面事件卡',
            'controlled': '控制区域', 'played': '已打出事件卡', 'cards': '已打出事件卡',
            'available': '未使用冒险者', 'bases': '据点', 'holes':'深渊洞穴', 'holes_or_variable':'洞穴或变动板块',
            'untagged':'无标记正面事件', 'permanent_cards':'有永久效果的事件', 'minimum_tags':'三种基础标记的最少数量', 'maximum_tags':'三种基础标记的最多数量',
            'strong_tiles':'两星以上非首领板块', 'boss_tiles':'首领板块', 'attached:self':'本卡上的冒险者',
            'attached_tiles:self':'本卡上的板块', 'counters:self':'本卡计数', 'earned_achievements':'已完成王权',
            'best_event_point':'指定事件的当前名声'}.get(stat, RESOURCE_NAMES.get(stat, stat))


def _scoring_summary(card):
    parts = []
    for rule in card.get('scoring', []):
        if rule.get('stat') == 'best_event_point':
            parts.append('终局指定一张已打出的正面事件，获得与该卡当前名声相同的名声')
            continue
        clause = ('终局%s至少%s时获得%s声望' % (_stat_label(rule['stat']),rule['threshold'],rule.get('point',1))
                  if 'threshold' in rule else '终局每%s%s获得%s声望' % (rule.get('per',1),_stat_label(rule['stat']),rule.get('point',1)))
        parts.append(clause + ('（最多%s分）' % rule['max'] if 'max' in rule else ''))
    return '；'.join(parts)


def _steps_summary(steps):
    labels = {'build':'执行据点化', 'explore':'执行探索', 'play':'打出一张事件卡', 'potion':'执行秘药行动',
              'purify':'净化一块已公开洞穴', 'reveal':'公开迷宫板块', 'peek':'私下查看迷宫并决定是否公开',
              'flip':'将事件卡翻至背面', 'supply':'从供应堆获得板块', 'consume_tiles':'支付持有的迷宫板块并结算收益',
              'attach_adventurer':'将未使用冒险者放在卡上', 'attach_tile':'将迷宫板块放在卡上',
              'discard_draw':'弃手牌并补抽', 'discard_gain':'弃手牌获得资源', 'treasure':'选择一个宝物',
              'extra_action':'执行额外行动', 'reveal_draw':'公开牌库顶卡并按原卡结算', 'play_facedown':'将手牌背面打出',
              'pass_left':'将此卡交给左手边玩家', 'downgrade_base':'将据点降为冒险者', 'replace':'替换地图板块',
              'pass_out':'休店：本季不再行动',
              'replace_hole':'将目标替换为洞穴', 'claim_replace':'获得目标板块并补充供应板块', 'counter':'在本卡上增加计数',
              'consumed_bonus':'按本次支付板块的星数或洞穴结算奖励'}
    parts = []
    for step in steps:
        op = step['op']
        if op=='branch':
            text = '选择其一：'+' / '.join(x['label'] for x in step['options'])
        elif op=='all':
            text = '所有玩家（含自己）：'+_effect_summary(step['effect'])
        elif op=='if':
            text = '满足原卡条件时：'+_effect_summary(step.get('effect',{}))+' '+_steps_summary(step.get('effect',{}).get('steps',[]))
        elif op=='pay_effect':
            text = '可追加支付'+'、'.join('%s%s'%(v,RESOURCE_NAMES.get(k,k)) for k,v in step.get('costs',{}).items())+'，按原卡结算'
        elif op=='pay_resource':
            text = '支付%s～%s%s，每点%s' % (step.get('min',1),step.get('max',1),RESOURCE_NAMES.get(step['resource'],step['resource']),_effect_summary(step.get('per',{})))
        elif op=='draw_achievement_select':
            text = '抽%s张未使用成就，保留%s张' % (step['count'],step.get('keep',1))
        elif op=='effect':
            text = _effect_summary(step.get('effect',{}))
        elif op=='siren_discount':
            text = '打出一张事件，可减少至多%s金币产能，每点产能抵%s金币' % (step['max'], step['discount_per'])
        elif op=='refresh_actions':
            text = '移除至多%s张卡（含本角色）的使用完毕标记' % step['max']
        elif op=='ruby_explore':
            text = '探索一次，复活祭坛有数字标记时减%s金币' % step['retreat_discount']
        elif op=='melissa_reveal_play':
            text = '公开牌库顶%s张，选择一张无视打出费用和条件打出，其余弃置' % step['count']
        elif op=='pen_reveal_use':
            text = '公开牌库顶%s张，选择一张结算打出效果，再弃置所有公开卡' % step['count']
        else:
            text = labels.get(op,'按原卡执行后续选择')
            if step.get('count',1)>1:
                text += ' ×%s'%step['count']
            if step.get('discount'):
                text += '（减免%s金币）'%step['discount']
            if step.get('free'):
                text += '（免基础金币费用）'
            if op=='explore' and step.get('hole_claim'):
                text += '（可探索深渊洞穴，按普通迷宫板块计算成本；BOSS除外）'
            if op=='extra_action' and step.get('explore_discount'):
                text += '（此时选择「探索」，必要成本-%s）'%step['explore_discount']
        parts.append(('可选：' if step.get('optional') else '')+text)
    return ' → '.join(parts)


def card_summary(card_or_id, steps_formatter=None):
    """Chinese complete supported effect text, plain text only."""
    card = _resolve(card_or_id)
    summarize_steps = steps_formatter or _steps_summary
    if not card:
        return '未知卡牌'
    if not card.get('available', False):
        return card.get('unavailable_reason', '尚未开放')
    if card.get('category') == 'achievement' or 'requirement' in card:
        return '%s；支付%s金币；%s声望%s' % (card.get('description', ''), card.get('price', 0),
            '基础' if card.get('scoring') else '', card.get('point', 0))
    parts = (['卡面原文摘录：'+card['printed_text']] if card.get('printed_text') else [])
    parts.append('规则说明：费用%s金币' % card.get('price', 0))
    effect = _effect_summary(card)
    if effect:
        parts.append(effect)
    if card.get('tags'):
        parts.append('获得标记：' + '、'.join(TAG_NAMES.get(t, t) for t in card['tags']))
    for condition in card.get('conditional', []):
        clauses = []
        if 'civ_max' in condition:
            clauses.append('文明不高于%s' % condition['civ_max'])
        if 'civ_min' in condition:
            clauses.append('文明至少%s' % condition['civ_min'])
        req = condition.get('requirements', {})
        if req.get('stat'):
            clauses.append('%s至少%s' % (_stat_label(req['stat']), req.get('value', 0)))
        elif req:
            clauses.append(requirement_summary({'verified': True, 'requirements': req}))
        parts.append('%s时：%s' % ('且'.join(clauses), _effect_summary(condition['effect'])))
    action = card.get('action', {})
    if action:
        cost = '、'.join('%s%s' % (v, RESOURCE_NAMES.get(k, k)) for k, v in action.get('costs', {}).items())
        gain = _effect_summary(action)
        action_parts = (['支付%s' % cost] if cost else []) + ([gain] if gain else [])
        if action.get('steps'):
            action_parts.append(summarize_steps(action['steps']))
        parts.append('每季特别行动：' + ('，'.join(action_parts) or '按原卡执行'))
    if card.get('consume_piece'):
        parts.append('另支付%s块迷宫板块' % card['consume_piece'])
    for key, amount in card.get('costs', {}).items():
        parts.append('另支付%s%s' % (amount, RESOURCE_NAMES.get(key, key)))
    if card.get('can_trans'):
        parts.append('可用力量折抵金币费用')
    if card.get('scoring'):
        parts.append(_scoring_summary(card))
    if card.get('steps'):
        parts.append(summarize_steps(card['steps']))
    events = {'card_tags':'获得带生活或人物标记的事件卡（每张一次）','play':'打出事件卡','tag':'获得对应标记','affection':'提升好感度','upgrade':'角色升级',
              'achievement':'完成王权','gain_tile':'获得迷宫板块','consume_tile':'支付迷宫板块','explore':'探索成功','civ':'因事件改变文明'}
    for rule in card.get('triggers',[]):
        parts.append('永久效果 · '+events.get(rule['event'],rule['event'])+'时：'+_effect_summary(rule['effect'])+' '+summarize_steps(rule['effect'].get('steps',[])))
    price_bonus = card.get('price_play_bonus')
    if price_bonus:
        remainders = '、'.join(map(str, price_bonus['remainders']))
        parts.append('永久效果 · 打出费用除以%s余%s的事件卡时，获得%s金币' %
                     (price_bonus['modulo'], remainders, price_bonus['gold']))
    threshold=card.get('passive',{}).get('explore_stars_discount')
    if threshold:
        parts.append('永久效果 · 探索目标≥%s星（含魔王）时，费用减少%s金币；探索费用最低10，可再用力量支付'%(threshold['min'],threshold['discount']))
    elif card.get('passive') or card.get('conditional_tags') or card.get('global_passive'):
        parts.append('其他永久条件以左侧原卡为准，游戏会自动计算')
    return '；'.join(parts)
