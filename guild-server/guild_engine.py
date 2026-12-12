"""Deterministic, JSON-serializable guild board-game engine (Python 3.9).

Only this module owns rules; clients must submit actions through ``apply``.
``turn`` is a player-list index, while action callers use the player's ID.
Research selections may arrive in any order. Exchange and discarding a held
achievement are free operations, including during research. A final-round pass
forfeits the player's remaining turns, following the official rulebook.

Content is supplied by guild_content. Optional RULES overrides are recorded in
saves. Development/exploration/endgame follow the official 2026 base
rulebook research, including its corrections to the earlier blog summary.
Multiplayer has no round cutoff unless explicitly configured. Solo options
use the supplied expansion rulebook's six-round challenge.
"""

from collections import Counter, deque
from contextlib import contextmanager
from copy import deepcopy
from functools import wraps
import json
import random

try:
    import guild_content as _content
except ModuleNotFoundError as exc:
    if exc.name != "guild_content":
        raise
    _content = None

CARDS = getattr(_content, "CARDS", {})
HEROES = getattr(_content, "HEROES", {})
CHARACTERS = getattr(_content, "CHARACTERS", {})
TILES = getattr(_content, "TILES", {})
ACHIEVEMENTS = getattr(_content, "ACHIEVEMENTS", {})
POTIONS = getattr(_content, "POTIONS", {})
PROLOGUES = getattr(_content, "PROLOGUES", {})
QUESTS = getattr(_content, "QUESTS", {})
from guild_content import QUEST_BOARD, asset
from guild_modes import board_layout
from guild_potions import potion_state, use_error
RESOURCES = ('gold', 'strength', 'pot', 'gold_pro', 'str_pro', 'pot_pro', 'wisdom', 'flash')
LABELS = {'gold': '金币', 'strength': '力量', 'pot': '秘药', 'gold_pro': '金币产能',
          'str_pro': '力量产能', 'pot_pro': '秘药产能', 'wisdom': '睿智', 'flash': '一闪',
          'territory': '控制区域', 'cards': '事件卡'}
RULES = getattr(_content, "RULES", {})
TAG_NAMES = getattr(_content, "TAG_NAMES", {})
TEST_GRANT_LIMIT = 9999
TEST_GRANTS = {
    'gold': '金币', 'strength': '战力',
    **{f'tag:{tag}': f'{label}标记' for tag, label in TAG_NAMES.items()},
    'wisdom': '睿智标记', 'flash': '一闪标记', 'contribution': '贡献标记',
    'festival_tokens': '庆典碎片', 'monster_tokens': '魔兽讨伐标记', 'gems': '宝石',
}
STARTING_RESOURCES = getattr(_content, "starting_resources", None)

DEFAULT_RULES = {
    "development_slots": {
        "gold": {"costs": {"gold": 20}},
        "strength": {"costs": {"strength": 3}},
        "pot": {"costs": {"pot": 2}},
        "territory": {"requirements": {"controlled": 3}},
        "cards": {"requirements": {"played": 8}},
    },
    "build_cost": 15,
    "adjacent_base_cost": 5,
    "exchange_rate": 3,
    "discard_achievement_gold": 5,
    "research_cost": 3,
    "initial_available": 2,
    "treasures": {
        "fame": {"name": "声望宝物", "point": 3},
        "industry": {"name": "工艺宝物", "point": 2, "gold_pro": 2, "str_pro": 1},
        "alchemy": {"name": "炼金宝物", "point": 2, "pot_pro": 1},
        "tags": {"name": "知识宝物", "point": 2, "tags": ["civ", "gold", "scrap"]},
        "potions": {"name": "秘药宝物", "point": 1, "pot": 2},
    },
    "initial_reveals": [[2, 0], [0, 2], [-2, 2], [-2, 0], [0, -2], [2, -2]],
    "retreat_penalty": 1,
    "edition": "Audited earlier-edition cards/blog retreat1; precise shared rules and treasures from official2026",
    "source": "https://drive.google.com/file/d/1bZBzLM2osEQKWaMgNDK4652620cXwGpO/view",
}
RESOURCE_KEYS = ("gold", "strength", "pot", "gold_pro", "str_pro", "pot_pro")
# Display labels live with the engine so the replay viewer never needs Ren'Py.
DEVELOPMENT_SLOT_LABELS = {"gold": "公会投资", "strength": "冒险训练", "pot": "秘药馈赠",
                           "territory": "拓展疆域", "cards": "经营有方"}
DIRECTIONS = ((1, 0), (0, 1), (-1, 1), (-1, 0), (0, -1), (1, -1))


def _zh(message):
    """Keep all rule rejection messages suitable for the Chinese game UI."""
    if any("\u4e00" <= char <= "\u9fff" for char in message):
        return message
    messages = {
        "The game is finished": "对局已经结束。",
        "It is not this player's turn": "现在不是你的行动回合。",
        "Finish research first": "请先等待所有玩家完成情报收集。",
        "Unknown player": "找不到该玩家。",
        "Unknown board cell": "找不到该地图格。",
        "tile must be a board cell ID": "请选择地图上的一个有效格子。",
        "Not enough strength": "力量不足。",
        "Card is not in hand": "手中没有这张卡牌。",
        "Card requirements are not met": "尚未满足这张卡的前置条件。",
        "Not enough loot tiles to consume": "可支付的已获得迷宫板块不足。",
        "Choose the required held loot tiles": "请选择要支付的迷宫板块。",
        "This card cannot use strength for its gold price": "这张卡不能用力量抵扣金币费用。",
        "Selected card copies are not available": "所选卡牌数量超过实际持有数量。",
        "cards must be a list of integer card IDs": "请选择有效的卡牌编号。",
        "Research is not available": "现在不能进行情报收集，或你已选牌完毕。",
        "Player already researched": "你已经完成了本轮选牌。",
        "Explore the border or a cell next to your adventurer": "只能探索外缘或相邻自己领地的未占领格，且需有可派遣冒险者。",
        "Build on your occupied cell without a base": "只能在自己尚未建设据点的领地上建设。",
        "Affection cannot exceed five": "好感度最多为五。",
        "Select one available development slot per affection": "请为每次发展选择一个可解锁的好感度条件。",
        "Development slots must be unused and distinct": "所选发展条件必须尚未解锁，且不能重复。",
        "Development slot requirements are not met": "尚未满足所选发展条件。",
        "Potion slot is unavailable": "该秘药行动本轮已使用，或当前人数不开放。",
        "Hero ability is not available": "看板娘没有可用能力，或本轮已经使用。",
        "Choose the required number of cards to discard": "请选择能力要求数量的手牌弃置。",
        "Card has no available action": "这张已打出的卡没有可用特别行动。",
        "Card action already used this round": "这张卡的特别行动本轮已使用。",
        "Unknown achievement": "找不到该王权卡。",
        "Achievement is unavailable": "该王权卡已被取得，或不在你的手中。",
        "Achievement is not held": "你没有持有这张私人王权卡。",
        "Achievement requirements are not met": "尚未满足这张王权卡的全部条件。",
        "Treasure is unavailable": "该宝物已被拿取，请选择剩余宝物。",
        "Choose a concealed ordinary tile": "请选择背面显示一星的普通迷宫板块。",
        "Unknown effect choice": "请选择有效的升级效果。",
        "Unknown civilization choice": "请选择文明增加或减少。",
        "Choose an affection slot": "请选择要免费解锁的好感度条件。",
    }
    if message in messages:
        return messages[message]
    if message.startswith("Not enough "):
        key = message[len("Not enough "):].split(" ")[0]
        return {"gold": "金币", "pot": "秘药", "strength": "力量", "gold_pro": "金币产能",
                "str_pro": "力量产能", "pot_pro": "秘药产能"}.get(key, "资源") + "不足。"
    if message.startswith("Unknown action type:"):
        return "无法识别该行动。"
    if "must be an integer" in message:
        return "数量或编号必须为有效的非负整数。"
    return "操作参数无效，或未满足规则要求。"


def _localized(method):
    @wraps(method)
    def wrapped(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except ValueError as exc:
            raise ValueError(_zh(str(exc))) from None
    return wrapped


def _integer(value, name, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError("%s must be an integer >= %s" % (name, minimum))
    return value


def _tuples(value):
    return tuple(_tuples(item) for item in value) if isinstance(value, list) else value


class Engine:
    """Authoritative game state, independent of UI, networking and Ren'Py."""

    @_localized
    def __init__(self, player_specs, seed=None, max_rounds=0, options=None):
        if not isinstance(player_specs, (list, tuple)) or not 1 <= len(player_specs) <= 5:
            raise ValueError("一场对局需要 1–5 位玩家")
        if not CARDS or not HEROES or not TILES:
            raise ValueError("guild_content must provide CARDS, HEROES and TILES")
        _integer(max_rounds, "max_rounds")
        self.rules = deepcopy(DEFAULT_RULES)
        self.rules.update(deepcopy(RULES))
        from guild_modes import normalize_options
        self.rules["options"] = normalize_options(options,len(player_specs))
        self.cards = _content.cards_for_mode(CARDS, self.rules["options"])
        self.state = {
            "version": 1, "phase": "research", "round": 1, "season": 3,
            "civ": 1, "miasma": 10 * len(player_specs), "turn": 0,
            "start_player": 0, "players": [], "board": [], "deck": [],
            "discard": [], "achievement_deck": [], "achievement_discard": [],
            "public_achievements": [], "potions_used": [],
            "treasure_pool": list(self.rules["treasures"]),
            "potions_disabled": ["gold", "strength"] if len(player_specs) == 2 else ["strength"] if len(player_specs) == 3 else [],
            "final_remaining": [], "final_actions_taken": 0,
            "scores": [], "winners": [], "max_rounds": max_rounds,
            "action_count": 0, "last_action": None, "log": [],
            "rng": json.loads(json.dumps(random.Random(seed).getstate())),
        }
        seen = set()
        face_pending = False
        for spec in player_specs:
            if not isinstance(spec, dict):
                raise ValueError("Invalid player specification")
            pid = spec.get("id")
            if type(pid) not in (int, str) or pid in seen or pid == "":
                raise ValueError("Player IDs must be unique integers or nonempty strings")
            seen.add(pid)
            # 房间先选人物（不分黑白面）。引擎按两版中较低的开局资源起步，
            # 情报收集结束后再选面并补足差额。
            character = spec.get("hero_character")
            face_here = character is not None
            if face_here:
                if not isinstance(character, str) or character not in CHARACTERS:
                    raise ValueError("Unknown character")
                candidates = [hero for hero in CHARACTERS[character]["variants"].values()
                              if HEROES.get(hero, {}).get("available", True)]
                if not candidates:
                    raise ValueError("Unknown hero")
                hero_id = spec.get("hero") or candidates[0]
                if hero_id not in candidates:
                    hero_id = candidates[0]
                allocation = {key: min(self._hero_allocation(hero)[key] for hero in candidates)
                              for key in RESOURCE_KEYS}
                face_pending = True
            else:
                hero_id = spec.get("hero", next(iter(HEROES)))
                if self.rules['options'].get('solo'):
                    hero_id = HEROES.get(hero_id,{}).get('solo_replacement',hero_id)
                if not isinstance(hero_id, str) or hero_id not in HEROES or not HEROES[hero_id].get('available', True):
                    raise ValueError("Unknown hero")
                character = HEROES[hero_id]["character"]
                allocation = self._hero_allocation(hero_id)
            hero = HEROES[hero_id]
            p = {"id": pid, "name": str(spec.get("name", pid)), "hero": hero_id,
                 "hero_character": character, "face_chosen": not face_here, "face_resources": allocation,
                 "bot": bool(spec.get("bot", False)), "connected": bool(spec.get("connected", True)), "affection": 0,
                 "available": self.rules["initial_available"], "hand": [],
                 "offered": [], "researched": False, "achievements": [],
                 "earned_achievements": [], "played": [], "tiles": [],
                 "used": [], "passed": False, "retreat": 0, "reputation": 0,
                 "treasures": [], "tags": [], "hero_level": 1,
                 "developed": []}
            for key in RESOURCE_KEYS:
                p[key] = _integer(allocation.get(key, 0), "hero " + key)
            self.state["players"].append(p)
        self.state["face_pending"] = face_pending
        # One physical scan per deck entry; dedicated cards belong to heroes.
        self.state["deck"] = [key for key, card in self.cards.items() if self._card_in_deck(card)]
        self._shuffle(self.state["deck"])
        self.state["achievement_deck"] = [k for k,v in ACHIEVEMENTS.items() if not v.get("solo")]
        self._shuffle(self.state["achievement_deck"])
        for unused in range(min(3, len(self.state["achievement_deck"]))):
            self.state["public_achievements"].append(self.state["achievement_deck"].pop())
        for p in self.state["players"]:
            self._draw_achievement(p, 2)
            p["offered"] = self._draw(8)
            if p.get("face_chosen", True):
                self._apply_hero_start(p)
        self._make_board()
        self._setup_variants()
        from guild_clock import sync
        sync(self)

    def _hero_allocation(self, hero_id):
        if STARTING_RESOURCES:
            return STARTING_RESOURCES(hero_id)
        return {key: _integer(HEROES[hero_id].get(key, 0), "hero " + key) for key in RESOURCE_KEYS}

    def _apply_hero_start(self, p):
        allocation = self._hero_allocation(p["hero"])
        for key in RESOURCE_KEYS:
            p[key] = _integer(allocation.get(key, 0), "hero " + key)
        self._apply_hero_draws(p)

    def _apply_hero_draws(self, p):
        hero = HEROES[p["hero"]]
        p["hand"].extend(self._draw(hero.get("draw", 0)))
        self._draw_achievement(p, hero.get("draw_achievement", hero.get("initial_achievements", 0)))
        self._gain_tags(p, hero.get("tags", []))

    def _shuffle(self, items):
        rng = random.Random()
        rng.setstate(_tuples(self.state["rng"]))
        rng.shuffle(items)
        self.state["rng"] = json.loads(json.dumps(rng.getstate()))

    def _draw(self, count):
        count = _integer(count, "draw")
        result = []
        for unused in range(count):
            if not self.state["deck"]:
                self.state["deck"], self.state["discard"] = self.state["discard"], []
                self._shuffle(self.state["deck"])
            if not self.state["deck"]:
                break
            result.append(self.state["deck"].pop())
        return result

    def _draw_achievement(self, player, count):
        for unused in range(_integer(count, "draw_achievement")):
            if not self.state["achievement_deck"]:
                break
            player["achievements"].append(self.state["achievement_deck"].pop())

    def _log(self, message, player=None):
        self.state['log_serial'] = self.state.get('log_serial',0)+1
        self.state["log"].append({"id": self.state['log_serial'], "message": message, "round": self.state["round"],
                                  "player": None if player is None else player["id"]})
        del self.state["log"][:-120]

    def _player(self, player_id):
        for player in self.state["players"]:
            if type(player["id"]) is type(player_id) and player["id"] == player_id:
                return player
        raise ValueError("Unknown player")

    def _cell(self, tile_id):
        if not isinstance(tile_id, str):
            raise ValueError("tile must be a board cell ID")
        for cell in self.state["board"]:
            if cell["id"] == tile_id:
                return cell
        raise ValueError("Unknown board cell")

    def _neighbors(self, cell):
        positions = {(cell["q"] + dq, cell["r"] + dr) for dq, dr in DIRECTIONS}
        return [other for other in self.state["board"] if (other["q"], other["r"]) in positions]

    def _bases(self, player):
        return sum(cell["owner"] == player["id"] and cell["base"] for cell in self.state["board"])

    def _tags(self, player):
        tags = Counter(player.get("tags", []))
        for card in player["played"]:
            tags.update(self.cards[card].get("tags", []))
        for loot in player["tiles"]:
            tags.update(TILES[loot].get("tags", []))
        return tags

    def _stat(self, player, stat):
        if stat in ("tiles", "pieces"):
            return len(player["tiles"])
        if stat in ("played", "cards"):
            return len(player["played"])
        if stat == "bases":
            return self._bases(player)
        if stat == "controlled":
            return sum(c["owner"] == player["id"] for c in self.state["board"])
        if stat == "tags":
            return sum(self._tags(player).values())
        if stat == "heart":
            return player["affection"]
        if stat == "earned_achievements":
            return len(player["earned_achievements"])
        if stat == "civ":
            return self.state["civ"]
        if stat.startswith("tag:"):
            return self._tags(player)[stat[4:]]
        if stat not in player or type(player[stat]) is not int:
            raise ValueError("Unsupported requirement stat: " + stat)
        return player[stat]

    def _requirements(self, player, req, tag_discount=False):
        if not req:
            return True
        if "any" in req and not any(self._requirements(player, r, tag_discount) for r in req["any"]):
            return False
        if "all" in req and not all(self._requirements(player, r, tag_discount) for r in req["all"]):
            return False
        if "stat" in req and self._stat(player, req["stat"]) < req.get("value", 0):
            return False
        actual_tags = self._tags(player)
        shortage = {tag: max(0, amount - actual_tags[tag]) for tag, amount in req.get("tags", {}).items()}
        passive = HEROES[player["hero"]].get("passive", {})
        discount = passive.get("tag_discount", {"tags": passive.get("discount_tags", []),
                                                "amount": passive.get("requirement_tag_discount", 0)}) if tag_discount else {}
        if isinstance(discount, int):
            discount = {"tags": ["civ", "gold", "scrap"], "amount": discount}
        discountable = discount.get("tags", [])
        if any(amount for tag, amount in shortage.items() if tag not in discountable):
            return False
        if sum(shortage.values()) > discount.get("amount", 0):
            return False
        for key in ("heart", "affection", "pieces", "tiles", "civ", "bases", "cards", "played",
                    "gold", "strength", "pot", "gold_pro", "str_pro", "pot_pro", "controlled"):
            if key in req and self._stat(player, key) < req[key]:
                return False
        return True

    def _gain_tags(self, player, tags, store=True):
        if store:
            player["tags"].extend(tags)
        passive = HEROES[player["hero"]].get("passive", {})
        rewards = passive.get("on_tag_strength", {})
        if isinstance(rewards, int):
            rewards = {"scrap": rewards}
        player["strength"] += sum(rewards.get(tag, 0) for tag in tags)

    def _pay(self, player, costs, preview=False):
        for key, amount in costs.items():
            if key not in RESOURCE_KEYS:
                raise ValueError("Unsupported payment: " + key)
            _integer(amount, "cost")
            if player[key] < amount:
                raise ValueError("Not enough " + key)
        for key, amount in costs.items():
            player[key] -= amount

    def _effects(self, player, effects, action=None):
        action = action or {}
        if not isinstance(effects, dict):
            raise ValueError("Invalid content effect")
        self._pay(player, effects.get("costs", {}))
        if "discard_min" in effects or "discard_max" in effects:
            cards = action.get("cards", action.get("discard", []))
            self._check_cards(cards, player["hand"])
            if not effects.get("discard_min", 0) <= len(cards) <= effects.get("discard_max", len(cards)):
                raise ValueError("Choose the required number of cards to discard")
            for card in cards:
                player["hand"].remove(card)
                self.state["discard"].append(card)
            player["gold"] += len(cards) * effects.get("gold_per_discard", 0)
        for key in RESOURCE_KEYS:
            value = effects.get(key, 0)
            if type(value) is not int:
                raise ValueError("Invalid resource effect")
            # Explicit costs must be paid; an impossible on-play effect is
            # skipped (official Q&A), not silently converted to a partial loss.
            if player[key] + value >= 0:
                player[key] += value
        if self.state["phase"] != "final":
            self.state["civ"] = max(1, self.state["civ"] + effects.get("civ", 0))
            self.state["miasma"] = max(0, self.state["miasma"] + effects.get("miasma", 0))
        player["reputation"] += effects.get("reputation", 0)
        player["gold"] += effects.get("gold_per_played", 0) * len(player["played"])
        for scaled in effects.get("scaled", []):
            resource = scaled["resource"]
            value = self._stat(player, scaled['stat']) // max(1, scaled.get('per',1))
            value = value*scaled.get('multiplier',1)+scaled.get('offset',0)
            value = max(scaled.get('min',-10**9),min(value,scaled.get('max',scaled.get('cap',10**9))))
            if self.rules.get('options',{}).get('solo') and 'solo_max' in scaled:
                value = min(value,scaled['solo_max'])
            player[resource] = max(0,player.get(resource,0)+value)
        player["hand"].extend(self._draw(effects.get("draw", 0)))
        self._draw_achievement(player, effects.get("draw_achievement", 0))
        self._gain_tags(player, effects.get("tags", []))
        if effects.get("affection", 0) and player["affection"] < 5:
            self._develop(player, min(5 - player["affection"], effects["affection"]), action, free=True)
        if effects.get("choices"):
            options = effects["choices"]
            if "choice" not in action:
                raise ValueError("Unknown effect choice")
            choice = _integer(action["choice"], "choice")
            if choice >= len(options):
                raise ValueError("Unknown effect choice")
            self._effects(player, options[choice], action)
        if "civ_choice" in effects:
            if "choice" not in action:
                raise ValueError("Unknown civilization choice")
            choice = _integer(action["choice"], "choice")
            if choice >= len(effects["civ_choice"]):
                raise ValueError("Unknown civilization choice")
            self._effects(player, {"civ": effects["civ_choice"][choice]}, action)

    @staticmethod
    def _check_cards(cards, available):
        if not isinstance(cards, list) or any(type(card) is not int for card in cards):
            raise ValueError("cards must be a list of integer card IDs")
        if Counter(cards) - Counter(available):
            raise ValueError("Selected card copies are not available")

    @_localized
    def apply(self, player_id, action_dict):
        """Apply one request atomically; malformed/illegal requests raise ValueError.

        A legal exploration that reveals an unaffordable tile is a successful
        request with outcome 'retreat'. It reveals the tile and consumes a turn.
        Validation errors, including invalid IDs and overspent strength, reveal
        nothing and do not change state or the random generator.
        """
        if not isinstance(action_dict, dict) or not isinstance(action_dict.get("type"), str):
            raise ValueError("Action must be a dictionary with a type")
        def private_keys(value):
            if isinstance(value,dict):
                return any(str(k).startswith('_') or private_keys(v) for k,v in value.items())
            return isinstance(value,list) and any(private_keys(v) for v in value)
        if private_keys(action_dict):
            raise ValueError('内部规则参数不能由玩家提交。')
        from guild_undo import record, restore
        if action_dict['type'] == 'undo':
            return restore(self, player_id, action_dict)
        trial = self.__class__.__new__(self.__class__)
        trial.cards = self.cards
        trial.state = deepcopy(self.state)
        trial.rules = deepcopy(self.rules)
        try:
            trial._apply(player_id, deepcopy(action_dict))
            trial.view(player_id)
        except ValueError as exc:
            raise ValueError(_zh(str(exc))) from None
        except (KeyError, TypeError, IndexError, OverflowError, AttributeError) as exc:
            raise ValueError("操作参数格式不正确。") from None
        before = self.state
        self.state = trial.state
        record(self, before, player_id, action_dict)
        from guild_clock import sync
        sync(self)
        return self.view(player_id)

    def _apply(self, player_id, action):
        p = self._player(player_id)
        phase = self.state["phase"]
        kind = action["type"]
        if phase == "finished":
            raise ValueError("The game is finished")
        # These rulebook conversions are free, not extra final-round actions.
        if kind == "exchange":
            amount = _integer(action.get("amount", 1), "amount", 1)
            self._pay(p, {"pot": amount})
            p["gold"] += amount * self.rules["exchange_rate"]
            self._log("%s将%s秘药兑换为%s金币。" % (p["name"], amount, amount * self.rules["exchange_rate"]), p)
            return
        if kind == "discard_achievement":
            achievement = action.get("id")
            if achievement not in p["achievements"]:
                raise ValueError("Achievement is not held")
            p["achievements"].remove(achievement)
            self.state["achievement_discard"].append(achievement)
            p["gold"] += self.rules["discard_achievement_gold"]
            self._log("%s弃置一张私人王权卡，获得%s金币。" % (p["name"], self.rules["discard_achievement_gold"]), p)
            return
        if kind == "research":
            if phase != "research" or p["researched"]:
                raise ValueError("Research is not available")
            cards = action.get("cards", [])
            self._check_cards(cards, p["offered"])
            self._pay(p, {"gold": len(cards) * self.rules["research_cost"]})
            p["hand"].extend(cards)
            remaining = Counter(p["offered"]) - Counter(cards)
            self.state["discard"].extend(remaining.elements())
            p["offered"] = []
            p["researched"] = True
            self._log("%s保留%s张情报卡。" % (p["name"], len(cards)), p)
            if all(other["researched"] for other in self.state["players"]):
                self.state["phase"] = "action"
                self.state["turn"] = self.state["start_player"]
            return
        if phase not in ("action", "final"):
            raise ValueError("Finish research first")
        index = self.state["turn"]
        if self.state["players"][index]["id"] != player_id or (p["passed"] and phase != "final"):
            raise ValueError("It is not this player's turn")
        outcome = "ok"
        if kind == "play":
            self._play(p, action)
        elif kind == "explore":
            outcome = self._explore(p, action)
        elif kind == "build":
            self._build(p, action.get("tile"))
        elif kind == "develop":
            self._develop(p, action.get("count", len(action.get("slots", [None]))), action)
        elif kind == "potion":
            self._potion(p, action)
        elif kind == "ability":
            ability = HEROES[p["hero"]].get("ability", {})
            if not ability or "ability" in p["used"]:
                raise ValueError("Hero ability is not available")
            self._effects(p, ability, action)
            p["used"].append("ability")
        elif kind == "card_action":
            card_id = _integer(action.get("card"), "card")
            if card_id not in p["played"] or not self.cards[card_id].get("action"):
                raise ValueError("Card has no available action")
            marker = "card:%s" % card_id
            if p["used"].count(marker) >= p["played"].count(card_id):
                raise ValueError("Card action already used this round")
            self._effects(p, self.cards[card_id]["action"], action)
            p["used"].append(marker)
        elif kind == "achievement":
            self._achievement(p, action)
        elif kind == "pass":
            p["passed"] = True
        else:
            raise ValueError("Unknown action type: " + kind)
        self.state["action_count"] += 1
        self.state["last_action"] = {"player": player_id, "type": kind, "outcome": outcome}
        if kind == "play":
            message = "%s打出了《%s》。" % (p["name"], self.cards[action["card"]].get("name", action["card"]))
        elif kind == "explore":
            result = {"explored": "探索成功", "retreat": "探索撤退", "hole": "发现深渊洞穴，获得额外行动"}[outcome]
            message = "%s在%s%s。" % (p["name"], action["tile"], result)
        elif kind == "build":
            message = "%s在%s建设据点。" % (p["name"], action["tile"])
        elif kind == "achievement":
            message = "%s完成了%s王权《%s》。" % (p["name"], "公开" if action.get("public") else "私人", ACHIEVEMENTS[action["id"]].get("name", action["id"]))
        else:
            message = "%s：%s。" % (p["name"], {"develop": "完成发展", "potion": "使用秘药行动",
                                                     "ability": "使用看板娘能力", "card_action": "使用卡牌特别行动", "pass": "休店"}[kind])
        self._log(message, p)
        if phase == "final":
            if outcome == "hole":
                return
            self.state["final_remaining"][index] -= 1
            if kind == "pass":
                self.state["final_remaining"][index] = 0
            self.state["final_actions_taken"] += 1
            if not any(self.state["final_remaining"]):
                self._finish()
            else:
                self._next_turn(index, final=True)
        elif outcome == "hole":
            # Common exploration of a hole grants the current player another
            # turn; endgame is checked after that complete turn sequence.
            pass
        elif self.state["miasma"] <= self.state["civ"] + 1:
            self._begin_final(index, "tracks")
        elif all(other["passed"] for other in self.state["players"]):
            if self.state["max_rounds"] and self.state["round"] >= self.state["max_rounds"]:
                self._begin_final(index, "round_limit")
            else:
                self._season()
        else:
            self._next_turn(index)

    def _play(self, player, action, free=False):
        card_id = _integer(action.get("card"), "card")
        if card_id not in player["hand"] or card_id not in self.cards:
            raise ValueError("Card is not in hand")
        card = self.cards[card_id]
        strength = _integer(action.get("strength", 0), "strength")
        if strength and (free or not card.get("can_trans", False)):
            raise ValueError("This card cannot use strength for its gold price")
        if not self._requirements(player, card.get("requirements", {}), tag_discount=True):
            raise ValueError("Card requirements are not met")
        consume = _integer(card.get("consume_piece", 0), "consume_piece")
        if len(player["tiles"]) < consume:
            raise ValueError("Not enough loot tiles to consume")
        pieces = action.get("pieces", player["tiles"][:consume])
        if not isinstance(pieces, list) or len(pieces) != consume or Counter(pieces) - Counter(player["tiles"]):
            raise ValueError("Choose the required held loot tiles")
        price = 0 if free else max(0, card.get("price", 0) - 5 * strength)
        self._pay(player, {"gold": price, "strength": strength})
        self._pay(player, card.get("costs", {}))
        for piece in pieces:
            player["tiles"].remove(piece)
        player["hand"].remove(card_id)
        # Tags on played cards remain in the tableau, so do not store twice.
        original_civ = self.state["civ"]
        player["played"].append(card_id)
        self._gain_tags(player, card.get("tags", []), store=False)
        effects = dict(card)
        effects.pop("costs", None)
        effects.pop("tags", None)
        self._effects(player, effects, action)
        for condition in card.get("conditional", []):
            if (condition.get("civ_min", 1) <= original_civ <= condition.get("civ_max", original_civ)
                    and self._requirements(player, condition.get("requirements", {}))):
                self._effects(player, condition.get("effect", {}), action)

    def can_explore(self, player_id, tile_id, allow_hole=False):
        """Read-only topology/availability helper; does not inspect hidden loot."""
        try:
            p, cell = self._player(player_id), self._cell(tile_id)
        except ValueError:
            return False
        border = max(abs(cell["q"]), abs(cell["r"]), abs(cell["q"] + cell["r"])) == 3
        adjacent = any(n["owner"] == player_id for n in self._neighbors(cell))
        hole = cell["revealed"] and TILES[cell["loot"]].get("ishole", False)
        return cell["owner"] is None and not hole and p["available"] > 0 and (border or adjacent)

    @_localized
    def explore_preview(self, player_id, tile_id, strength=0):
        p, cell = self._player(player_id), self._cell(tile_id)
        strength = _integer(strength, "strength")
        if strength > p["strength"]:
            raise ValueError("Not enough strength")
        neighbor_stars = sum(self._visible_stars(n) for n in self._neighbors(cell) if n["owner"] is None)
        stars = self._visible_stars(cell)
        uncertain = not cell["revealed"]
        possible = [tile.get("star", 0) for tile in TILES.values()]
        low = min(possible) if uncertain else stars
        high = max(possible) if uncertain else stars
        cost = lambda s: max(0, max(10, 5 * (s + neighbor_stars)) - 5 * strength)
        return {"eligible": self.can_explore(player_id, tile_id), "cost": cost(stars),
                "min_cost": cost(low), "max_cost": cost(high), "uncertain": uncertain,
                "stars": stars, "neighbor_stars": neighbor_stars, "strength": strength}

    def _visible_stars(self, cell):
        if cell["owner"] is not None:
            return 0
        if cell["revealed"]:
            return TILES[cell["loot"]].get("star", 0)
        return 3 if cell["q"] == cell["r"] == 0 else 1

    def _explore(self, player, action):
        cell = self._cell(action.get("tile"))
        strength = _integer(action.get("strength", 0), "strength")
        if not self.can_explore(player["id"], cell["id"]):
            raise ValueError("Explore the border or a cell next to your adventurer")
        if strength > player["strength"]:
            raise ValueError("Not enough strength")
        cell["revealed"] = True
        if TILES[cell["loot"]].get("ishole"):
            return "hole"
        cost = self.explore_preview(player["id"], cell["id"], strength)["cost"]
        if player["gold"] < cost:
            player["retreat"] += self.rules["retreat_penalty"]
            if cell["q"] == cell["r"] == 0:
                cell["revealed"] = False
            return "retreat"
        self._pay(player, {"gold": cost, "strength": strength})
        player["available"] -= 1
        cell["owner"] = player["id"]
        self._take_loot(player, cell["loot"], action)
        for neighbor in self._neighbors(cell):
            if neighbor["base"] and neighbor["owner"] is not None:
                self._player(neighbor["owner"])["pot"] += 1
                player["pot"] += 1
        return "explored"

    def _take_loot(self, player, loot_id, action=None):
        loot = TILES[loot_id]
        player["tiles"].append(loot_id)
        effects = dict(loot)
        effects.pop("tags", None)
        self._effects(player, effects, action)
        self._gain_tags(player, loot.get("tags", []), store=False)
        if self.state["phase"] != "final":
            self.state["miasma"] = max(0, self.state["miasma"] - loot.get("star", 0))
        if loot.get("treasure") and self.state["treasure_pool"]:
            choice = (action or {}).get("treasure", self.state["treasure_pool"][0])
            if choice not in self.state["treasure_pool"]:
                raise ValueError("Treasure is unavailable")
            self.state["treasure_pool"].remove(choice)
            player["treasures"].append(choice)
            self._effects(player, self.rules["treasures"][choice], action)

    @_localized
    def build_cost(self, player_id, tile_id):
        p, cell = self._player(player_id), self._cell(tile_id)
        if cell["owner"] != p["id"] or cell["base"]:
            raise ValueError("Build on your occupied cell without a base")
        return self.rules["build_cost"] + self.rules["adjacent_base_cost"] * sum(n["base"] for n in self._neighbors(cell))

    def _build(self, player, tile_id, free=False):
        cost = self.build_cost(player["id"], tile_id)
        self._pay(player, {"gold": cost - self.rules["build_cost"] if free else cost})
        self._cell(tile_id)["base"] = True

    def _develop(self, player, count, action, free=False):
        count = _integer(count, "count", 1)
        if player["affection"] + count > 5:
            raise ValueError("Affection cannot exceed five")
        slots = self.rules["development_slots"]
        selected = action.get("slots")
        if free and selected is None:
            raise ValueError("Choose an affection slot")
        if isinstance(selected, list):
            selected = ["territory" if slot == "tiles" else slot for slot in selected]
        if selected is None:
            selected = []
            budget = {key: player[key] for key in RESOURCE_KEYS}
            for key, definition in slots.items():
                if key in player["developed"]:
                    continue
                costs = definition.get("costs", {})
                if free or (self._requirements(player, definition.get("requirements", {}))
                            and all(budget[k] >= v for k, v in costs.items())):
                    selected.append(key)
                    if not free:
                        for k, v in costs.items():
                            budget[k] -= v
                if len(selected) == count:
                    break
        if not isinstance(selected, list) or len(selected) != count or any(not isinstance(key, str) for key in selected):
            raise ValueError("Select one available development slot per affection")
        if len(set(selected)) != count or any(key not in slots or key in player["developed"] for key in selected):
            raise ValueError("Development slots must be unused and distinct")
        costs = Counter()
        for key in selected:
            if not free and not self._requirements(player, slots[key].get("requirements", {})):
                raise ValueError("Development slot requirements are not met")
            if not free:
                costs.update(slots[key].get("costs", {}))
        self._pay(player, costs)
        # All development draws precede either rank upgrade (official Q&A).
        player["hand"].extend(self._draw(count))
        for key in selected:
            player["developed"].append(key)
            player["affection"] += 1
            player["available"] += 1
            passive = HEROES[player["hero"]].get("passive", {})
            player["strength"] += passive.get("on_affection_strength", 0)
            level = {2: 2, 5: 3}.get(player["affection"])
            if level:
                player["hero_level"] = level
                upgrade = HEROES[player["hero"]].get("upgrade%s" % level, {})
                choice_action = dict(action)
                choices = action.get("choices", {})
                if str(level) in choices:
                    choice_action["choice"] = choices[str(level)]
                self._effects(player, upgrade, choice_action)
                if upgrade.get("claim_hidden_star") is not None or upgrade.get("claim_hidden_tile"):
                    target = action.get("tile", action.get("target"))
                    options = [c for c in self.state["board"] if not c["revealed"] and c["owner"] is None
                               and not c["q"] == c["r"] == 0]
                    if options:
                        if target is None:
                            raise ValueError("Choose a concealed ordinary tile")
                        cell = self._cell(target)
                        if cell not in options:
                            raise ValueError("Choose a concealed ordinary tile")
                        self._take_loot(player, cell["loot"], action)
                        ordinary = [key for key, t in TILES.items() if not t.get("boss") and key != "boss" and t.get("image") != 18]
                        self._shuffle(ordinary)
                        cell["loot"] = ordinary[0]
                if "claim_achievement_discount" in upgrade or "achievement_discount" in upgrade:
                    target = action.get("achievement")
                    if target is not None:
                        claim = dict(target) if isinstance(target, dict) else {"id": target, "public": action.get("public", False)}
                        self._achievement(player, claim, discount=upgrade.get("claim_achievement_discount", upgrade.get("achievement_discount", 0)))

    def _potion(self, player, action):
        from guild_potions import use_error
        error = use_error(self, player, action)
        if error:
            raise ValueError(error)
        option = action.get("option")
        potion = POTIONS[option]
        target = action.get("target")
        effect = potion.get("effect", {})
        self._pay(player, {"pot": potion.get("cost", 0)})
        if option == "build" or effect.get("build"):
            self._build(player, target, free=True)
        elif option == "free_card" or effect.get("free_card"):
            target_action = {key: deepcopy(value) for key, value in action.items()
                             if key not in ("type", "option", "target")}
            target_action.update(dict(target) if isinstance(target, dict) else {"card": target})
            self._play(player, target_action, free=True)
        self._effects(player, effect, action)
        self.state["potions_used"].append(option)

    def _achievement_payment(self, player, action, discount=0):
        aid = action.get("id")
        public = action.get("public", False)
        if type(public) is not bool or not isinstance(aid, str) or aid not in ACHIEVEMENTS:
            raise ValueError("Unknown achievement")
        source = self.state["public_achievements"] if public else player["achievements"]
        if aid not in source:
            raise ValueError("Achievement is unavailable")
        card = ACHIEVEMENTS[aid]
        if card.get("solo"):
            if not self.rules["options"].get("solo") or not public:
                raise ValueError("这项单人王权已经达成或未开放。")
            if not self._requirements(player, card.get("requirements", {})):
                raise ValueError("未满足单人王权条件。")
            cost = max(0, card["price"] - discount)
            strength = max(0, (cost - player["gold"] + 4) // 5) if card.get("can_trans") else 0
            return (dict(gold=max(0, cost - 5 * strength), strength=strength),)
        if not self._requirements(player, card.get("requirement", {})) or not self._requirements(player, card.get("requirements", {})):
            raise ValueError("Achievement requirements are not met")
        strength = _integer(action.get("strength", 0), "strength")
        if strength and not (card.get("can_trans", False) or
                             self._has_passive(player, 'strength_as_gold')):
            raise ValueError("This card cannot use strength for its gold price")
        maximum = (max(0,card.get('price',0)-discount)+4)//5
        if strength > maximum:
            raise ValueError('力量折抵超过费用上限，本次最多使用%s点力量。' % maximum)
        return (dict(gold=max(0, card.get("price", 0) - discount - 5 * strength), strength=strength),
                card.get("costs", {}))

    def _achievement(self, player, action, discount=0):
        for costs in self._achievement_payment(player, action, discount):
            self._pay(player, costs)
        aid = action["id"]
        public = action.get("public", False)
        source = self.state["public_achievements"] if public else player["achievements"]
        card = ACHIEVEMENTS[aid]
        source.remove(aid)
        player["earned_achievements"].append(aid)
        player["reputation"] += int(public)
        self._effects(player, card.get("effect", {}), action)

    def _next_turn(self, index, final=False):
        players = self.state["players"]
        for distance in range(1, len(players) + 1):
            candidate = (index + distance) % len(players)
            eligible = self.state["final_remaining"][candidate] > 0 if final else not players[candidate]["passed"]
            if eligible:
                self.state["turn"] = candidate
                return
        raise ValueError("No next player")

    def _season(self):
        season = self.state["season"]
        for p in self.state["players"]:
            for resource, production in (("gold", "gold_pro"), ("strength", "str_pro"), ("pot", "pot_pro")):
                p[resource] += p[production]
            if season == 0:
                p["strength"] += 1
            elif season == 1:
                p["pot"] += 1
            elif season == 2:
                p["gold"] += 5
            p["used"] = []
            p["passed"] = False
            p["researched"] = False
            p["offered"] = self._draw(4)
        self.state["potions_used"] = []
        self.state["round"] += 1
        self.state["season"] = (season + 1) % 4
        self.state["start_player"] = (self.state["start_player"] + 1) % len(self.state["players"])
        self.state["turn"] = self.state["start_player"]
        self.state["phase"] = "research"
        self._log("所有玩家完成生产，进入第%s轮情报收集。" % self.state["round"])

    def _begin_final(self, index, reason):
        self.state["phase"] = "final"
        self.state["final_reason"] = reason
        self.state["final_remaining"] = [2] * len(self.state["players"])
        for player in self.state["players"]:
            player["passed"] = False
            payout = min(20, player["gold_pro"])
            player["gold"] += payout
            player["gold_pro"] -= payout
        self._next_turn(index, final=True)
        self._log("文明与瘴气接近，进入终局：减少至多20金币产能并取得等量金币，每人最多两次行动。")

    def _points(self, player, item):
        points = item.get("point", 0)
        scoring = item.get("scoring", [])
        if isinstance(scoring, dict):
            scoring = [scoring]
        for rule in scoring:
            earned = self._stat(player, rule["stat"]) // max(1, rule.get("per", 1)) * rule.get("point", 1)
            points += min(earned, rule.get("max", earned))
        points += sum(self._tags(player)[tag] * value for tag, value in item.get("point_per_tag", {}).items())
        return points

    @_localized
    def score_breakdown(self, player_id):
        p = self._player(player_id)
        grid = sum(min(3, 4 - max(abs(c["q"]), abs(c["r"]), abs(c["q"] + c["r"]))) * (2 if c["base"] else 1)
                   for c in self.state["board"] if c["owner"] == player_id)
        hero = HEROES[p["hero"]]
        points = hero.get("points", 0) if p["hero_level"] >= 3 else 0
        return {"hero": points, "grid": grid,
                "loot": sum(self._points(p, TILES[key]) for key in p["tiles"]),
                "cards": sum(self._points(p, self.cards[key]) for key in p["played"]),
                "achievements": sum(self._points(p, ACHIEVEMENTS[key]) for key in p["earned_achievements"]),
                "reputation": p["reputation"], "treasures": sum(self.rules["treasures"][key]["point"] for key in p["treasures"]), "retreat": -p["retreat"]}

    def _finish(self):
        self.state["phase"] = "finished"
        rows = []
        for p in self.state["players"]:
            breakdown = self.score_breakdown(p["id"])
            rows.append({"id": p["id"], "name": p["name"], "score": sum(breakdown.values()),
                         "total": sum(breakdown.values()), "breakdown": breakdown,
                         "bases": self._bases(p),
                         "adventurers": sum(c["owner"] == p["id"] for c in self.state["board"]),
                         "cardpoints": breakdown["cards"], "card_count": len(p["played"])})
        key = lambda row: (row["score"], row["bases"], row["adventurers"], row["card_count"])
        rows.sort(key=key, reverse=True)
        previous = None
        for i, row in enumerate(rows):
            if previous is None or key(row) != previous:
                rank = i + 1
            row["rank"] = rank
            previous = key(row)
        self.state["scores"] = rows
        self.state["winners"] = [row["id"] for row in rows if row["rank"] == 1]
        self._log("对局结束，已结算最终分数与排名。")

    @_localized
    def view(self, player_id=None, reveal=False):
        """Detached snapshot.

        Spectators never receive any player's private cards while ``reveal`` is
        false. The durable replay recorder passes ``reveal=True`` so the
        read-only archive can show every seat's hand, board and developments.
        """
        if player_id is not None:
            self._player(player_id)
        view = {key: deepcopy(value) for key, value in self.state.items()
                if key not in ("rng", "deck", "discard", "achievement_deck", "achievement_discard", "_clock")}
        from guild_clock import snapshot
        view['clock'] = snapshot(self)
        from guild_undo import available
        can_undo = available(self, player_id)
        view['undo'] = dict(available=can_undo,
                            id=self._undo_checkpoint['id'] if can_undo else None)
        view["rules"] = deepcopy(self.rules)
        view["treasures_available"] = [dict(deepcopy(self.rules["treasures"][key]), id=key) for key in self.state["treasure_pool"]]
        for player in view["players"]:
            player["developed_slots"] = player["developed"][:]
            player["hand_count"] = len(player["hand"])
            player["offered_count"] = len(player["offered"])
            player["achievement_count"] = len(player["achievements"])
            player["score_breakdown"] = self.score_breakdown(player["id"])
            player["score"] = sum(player["score_breakdown"].values())
            player["tag_counts"] = dict(self._tags(player))
            if not reveal and player["id"] != player_id:
                for key in ("hand", "offered", "achievements"):
                    player.pop(key)
        if player_id is not None:
            seat = self._player(player_id)
            for slot in view.get("quests", []):
                if isinstance(slot, dict) and not slot.get("done"):
                    slot["ready"] = bool(self._quest_met(seat, int(slot.get("card", 0))))
            can_show_actions = not seat.get("passed") and self.state["phase"] in ("action", "final")
            if can_show_actions:
                from guild_action_previews import achievement_previews
                quotes = achievement_previews(self, seat)
                view["hints"] = self._hints(seat, quotes)
                if self.state["players"][self.state["turn"]]["id"] == player_id and not self.state.get("pending"):
                    current = next(player for player in view["players"] if player["id"] == player_id)
                    current["action_previews"] = {"achievements": quotes}
            else:
                view["hints"] = {}
        for cell in view["board"]:
            cell["point"] = min(3, 4 - max(abs(cell["q"]), abs(cell["r"]), abs(cell["q"] + cell["r"])))
            if cell["revealed"]:
                tile = TILES[cell["loot"]]
                cell["star"] = tile.get("star", 0)
                cell["image"] = tile.get("image", 0)
                cell["name"] = tile.get("name", cell["loot"])
            else:
                cell.pop("loot")
                cell["image"] = 17 if cell["q"] == cell["r"] == 0 else 2
        return view

    def _hints(self, player, achievement_quotes):
        """Read-only reminder list: what this seat could still do right now."""
        hints = {}
        claimable = []
        for offers in achievement_quotes.values():
            claimable.extend(aid for aid, payments in offers.items()
                             if any(not quote.get("error") for quote in payments))
        if claimable:
            hints["achievements"] = claimable
        slots = self.rules["development_slots"]
        developable = [key for key in slots if key not in player["developed"]
                       and self._requirements(player, slots[key].get("requirements", {}))
                       and self._affordable(player, slots[key].get("costs", {}))]
        if developable and player["affection"] < 5:
            hints["develop"] = developable
        ability = HEROES.get(player["hero"], {}).get("ability", {})
        if ability and "ability" not in player["used"] and player["hero_level"] <= ability.get("max_level", 3):
            hints["ability"] = True
        card_actions = [i for i, card, meta in self._active_cards(player)
                        if card.get("available", False) and card.get("action") and meta.get("used_round") != self.state["round"]
                        and self._requirements(player, card["action"].get("requirements", {}))
                        and len(self.state["players"]) >= card["action"].get("min_players", 1)]
        if card_actions:
            hints["card_actions"] = len(card_actions)
        acts = []
        options = self.rules["options"]
        if options.get("solo") and self.state.get("mercenary_supply") and self._affordable(player, {"gold": 15}):
            acts.append("hire")
        if options.get("monster_quests"):
            season = (self.state["season"] + 1) % 4
            supply = self.state.get("monster_supply", [])
            if season < len(supply) and supply[season] and self._affordable(player, {"strength": 2 if season < 2 else 3}):
                acts.append("monster_hunt")
        if options.get("scouts"):
            ways = ["gold"] + (["strength"] if len(self.state["players"]) >= 4 else [])
            if self._scout_targets(player) and any(kind not in self.state["scouts_used"] and self._affordable(player, {"gold": 3} if kind == "gold" else {"strength": 1}) for kind in ways):
                acts.append("scout")
        if options.get("forest"):
            used = self.state.setdefault("forest_used", [])
            if any(cell["revealed"] and cell["owner"] is None and not self._tile_locked(cell) and TILES[cell["loot"]].get("ishole")
                   and any(n["owner"] == player["id"] for n in self._neighbors(cell)) for cell in self.state["board"]):
                if ("strength" not in used and self._affordable(player, {"strength": 2})) or ("festival" not in used and player.get("festival_tokens", 0) >= 1):
                    acts.append("forest_purify")
        if options.get("dragon"):
            dragon = self.state.get("dragon", {})
            if dragon.get("active"):
                cell = self._cell(dragon["tile"])
                if any(n["owner"] == player["id"] for n in self._neighbors(cell)):
                    cost = 5 * (3 + sum(self._visible_stars(n) for n in self._neighbors(cell)))
                    if player["gold"] + 5 * player["strength"] >= cost:
                        acts.append("dragon_hunt")
        if acts:
            hints["expansions"] = acts
        potions = []
        from guild_potions import use_error
        for key in POTIONS:
            if not use_error(self, player, {"type": "potion", "option": key}):
                potions.append(key)
        if potions:
            hints["potions"] = potions
        return hints

    def replay_catalog(self):
        """Compact, JSON-safe lookup tables for the read-only replay viewer.

        The archive page has no access to Ren'Py or the game content modules, so
        every id stored in a snapshot is paired with a display name, the score
        fields it prints and a portrait URL under the replay website.
        """
        numeric = ("gold", "strength", "pot", "gold_pro", "str_pro", "pot_pro", "civ", "point", "draw", "affection")
        cards = {}
        for key, card in self.cards.items():
            entry = {"name": card.get("name", str(key)), "price": card.get("price", 0),
                     "kind": card.get("kind", "event"), "tags": list(card.get("tags", [])),
                     "image": card.get("image", key)}
            entry.update({field: card[field] for field in numeric if card.get(field)})
            cards[str(key)] = entry
        tiles = {key: {"name": tile.get("name", key), "star": tile.get("star", 0),
                       "point": tile.get("point", 0), "image": tile.get("image", 0),
                       "art": "/assets/tiles/%s.png" % key}
                 for key, tile in TILES.items()}
        achievements = {key: {"name": item.get("name", key), "point": item.get("point", 0),
                              "image": item.get("image", 0)}
                        for key, item in ACHIEVEMENTS.items()}
        heroes = {}
        for key, hero in HEROES.items():
            image = hero.get("image", 0)
            heroes[key] = {"name": hero.get("name", key), "subtitle": hero.get("subtitle", ""),
                           "character": hero.get("character", key), "variant": hero.get("variant", "white"),
                           "points": hero.get("points", 0), "images": list(hero.get("images", [])),
                           "description": hero.get("description", ""),
                           "portrait": "/assets/portraits/%s.png" % key}
        return {"cards": cards, "tiles": tiles, "achievements": achievements, "heroes": heroes,
                "slots": {key: {"name": DEVELOPMENT_SLOT_LABELS.get(key, key)} for key in self.rules["development_slots"]},
                "treasures": {key: {"name": data.get("name", key), "point": data.get("point", 0)}
                              for key, data in self.rules["treasures"].items()},
                "tags": dict(TAG_NAMES)}

    def export(self):
        """Private save data; never send this to remote players or spectators."""
        return {"version": 1, "card_step_schema": _content.CARD_STEP_SCHEMA,
                "state": deepcopy(self.state), "rules": deepcopy(self.rules)}

    @classmethod
    @_localized
    def restore(cls, data):
        """Restore a trusted private save, including its deterministic RNG state."""
        try:
            if isinstance(data, str):
                data = json.loads(data)
            if not isinstance(data, dict) or data.get("version") != 1:
                raise ValueError("Unsupported save version")
            obj = cls.__new__(cls)
            obj.state = deepcopy(data["state"])
            obj.rules = deepcopy(DEFAULT_RULES)
            obj.rules.update(deepcopy(data.get("rules", {})))
            obj.cards = _content.cards_for_mode(CARDS, obj.rules.get("options", {}))
            if obj.state["phase"] not in ("face", "draft", "research", "action", "final", "finished"):
                raise ValueError("Invalid saved phase")
            if not 1 <= len(obj.state["players"]) <= 5:
                raise ValueError("Invalid saved game size")
            from guild_modes import board_layout
            cells, big = board_layout(obj.rules.get("options", {}), len(obj.state["players"]))
            if len(obj.state["board"]) != len(cells):
                raise ValueError("Invalid saved board")
            if not 0 <= obj.state["turn"] < len(obj.state["players"]):
                raise ValueError("Invalid saved turn")
            if data.get("card_step_schema", 1) < _content.CARD_STEP_SCHEMA:
                _content.upgrade_saved_card_steps(obj.state, obj.cards)
            rng = random.Random()
            rng.setstate(_tuples(obj.state["rng"]))
            json.dumps(obj.state, allow_nan=False)
            obj.view()
            return obj
        except (KeyError, TypeError, IndexError, OverflowError, AttributeError) as exc:
            raise ValueError("Invalid saved game: %s" % exc) from None

    def bot_action(self, player_id):
        """Internal deterministic simulation policy, with no hidden-map lookahead.

        The caller explicitly requests each step; this never schedules a bot,
        replaces a human, mutates state, or exposes an AI player in the UI.
        """
        p = self._player(player_id)
        if self.state["phase"] == "finished":
            raise ValueError("The game is finished")
        if self.state['phase'] == 'face':
            from guild_face_select import auto_action
            return auto_action(self, p)
        if self.state['phase'] == 'draft' and not self.state.get('pending'):
            if p['draft_choice'] is not None:
                raise ValueError('请等待其他玩家完成轮抽。')
            return dict(type='draft_pick', draft_step=self.state['draft_step'], index=0)
        if self.state["phase"] == "research":
            if p["researched"]:
                raise ValueError("Player already researched")
            # Reserve enough cash to actually develop/explore after buying.
            budget = max(0, p["gold"] - 20)
            wanted = []
            ranked = sorted(p["offered"], key=lambda c: (
                self.cards[c].get("gold_pro", 0) * 4 + self.cards[c].get("civ", 0) * 5
                + self.cards[c].get("pot_pro", 0) * 3 + self.cards[c].get("gold", 0)
                - self.cards[c].get("price", 0) / 3), reverse=True)
            for card in ranked[:2]:
                if budget >= self.rules["research_cost"] and len(p["hand"]) + len(wanted) < 8:
                    wanted.append(card)
                    budget -= self.rules["research_cost"]
            return {"type": "research", "cards": wanted}
        if self.state["players"][self.state["turn"]]["id"] != player_id:
            raise ValueError("It is not this player's turn")
        candidates = []
        final = self.state["phase"] == "final"
        def offer(value, action):
            # Internal simulations choose explicitly using public information.
            action = dict(action)
            action["choice"] = 1 if len(HEROES[p["hero"]].get("upgrade3", {}).get("choices", [])) > 1 else 0
            action["choices"] = {"3": action["choice"]}
            if action["type"] in ("play", "potion"):
                cid = action.get("card", action.get("target") if action.get("option") == "free_card" else None)
                if type(cid) is int and cid in self.cards and self.cards[cid].get("affection") and p["affection"] < 5:
                    action["slots"] = [key for key in self.rules["development_slots"] if key not in p["developed"]][:self.cards[cid]["affection"]]
                    if action.get("option") == "free_card":
                        action["target"] = {"card": cid, "slots": action["slots"], "choice": action["choice"]}
            if p["affection"] == 4 and HEROES[p["hero"]].get("upgrade3", {}).get("claim_hidden_star"):
                targets = [c["id"] for c in self.state["board"] if not c["revealed"] and c["owner"] is None and c["id"] != "0,0"]
                if targets and action["type"] in ("develop", "play"):
                    action["tile"] = targets[0]
            candidates.append((value, len(candidates), action))
        for aid in p["achievements"]:
            offer(40 if final else 12, {"type": "achievement", "id": aid})
        for aid in self.state["public_achievements"]:
            offer(45 if final else 14, {"type": "achievement", "id": aid, "public": True})
        for cid in set(p["hand"]):
            card = self.cards[cid]
            value = 3 + card.get("gold_pro", 0) * (1 if final else 6) + card.get("pot_pro", 0) * 5
            value += card.get("civ", 0) * 9 + card.get("point", 0) * (6 if final else 1)
            value += card.get("gold", 0) / 2 + card.get("draw", 0) - card.get("price", 0) / 5
            spent = min(p["strength"], (card.get("price", 0) + 4) // 5) if card.get("can_trans") else 0
            offer(value, {"type": "play", "card": cid, "strength": spent})
            if p["pot"] >= 3:
                offer(value + card.get("price", 0) / 4, {"type": "potion", "option": "free_card", "target": cid})
        for cell in self.state["board"]:
            if self.can_explore(player_id, cell["id"]):
                initial = self.explore_preview(player_id, cell["id"])
                spent = min(p["strength"], max(0, initial["stars"] + initial["neighbor_stars"] - 2))
                preview = self.explore_preview(player_id, cell["id"], spent)
                if p["gold"] >= preview["max_cost"]:
                    star = preview["stars"]
                    offer(26 + star * 3 - preview["cost"] / 8, {"type": "explore", "tile": cell["id"], "strength": spent})
            if cell["owner"] == player_id and not cell["base"]:
                offer(25 if final else 5, {"type": "build", "tile": cell["id"]})
                offer(28 if final else 8, {"type": "potion", "option": "build", "target": cell["id"]})
        if p["affection"] < 5:
            offer(32 if p["available"] == 0 else 9, {"type": "develop"})
        offer(36 if p["available"] == 0 else 16, {"type": "potion", "option": "knowledge"})
        if p["gold"] < 25:
            offer(35, {"type": "potion", "option": "gold"})
        if p["strength"] < 3:
            offer(10, {"type": "potion", "option": "strength"})
            offer(8, {"type": "potion", "option": "power"})
        ability = HEROES[p["hero"]].get("ability", {})
        ability_action = {"type": "ability"}
        if ability.get("discard_min"):
            ability_action["cards"] = p["hand"][:ability["discard_min"]]
        offer(7, ability_action)
        for cid in set(p["played"]):
            offer(8, {"type": "card_action", "card": cid})
        # Trial validation never touches the real state or observes concealed
        # exploration outcomes: only conservatively affordable explores enter.
        for unused, order, action in sorted(candidates, key=lambda row: (-row[0], row[1])):
            trial = self.__class__.__new__(self.__class__)
            trial.cards = self.cards
            trial.state, trial.rules = deepcopy(self.state), deepcopy(self.rules)
            try:
                trial._apply(player_id, deepcopy(action))
                return action
            except (ValueError, KeyError, TypeError, IndexError):
                continue
        return {"type": "pass"}

    DEVELOPMENT_FESTIVAL_CAPS = {'gold': 4, 'strength': 3, 'pot': 2}
    @_localized
    def _core___init__(self, player_specs, seed=None, max_rounds=0, options=None):
        if not isinstance(player_specs, (list, tuple)) or not 1 <= len(player_specs) <= 5:
            raise ValueError("一场对局需要 1–5 位玩家")
        if not CARDS or not HEROES or not TILES:
            raise ValueError("guild_content must provide CARDS, HEROES and TILES")
        _integer(max_rounds, "max_rounds")
        self.rules = deepcopy(DEFAULT_RULES)
        self.rules.update(deepcopy(RULES))
        from guild_modes import normalize_options
        self.rules["options"] = normalize_options(options,len(player_specs))
        self.cards = _content.cards_for_mode(CARDS, self.rules["options"])
        self.state = {
            "version": 1, "phase": "research", "round": 1, "season": 3,
            "civ": 1, "miasma": 10 * len(player_specs), "turn": 0,
            "start_player": 0, "players": [], "board": [], "deck": [],
            "discard": [], "achievement_deck": [], "achievement_discard": [],
            "public_achievements": [], "potions_used": [],
            "treasure_pool": list(self.rules["treasures"]),
            "potions_disabled": ["gold", "strength"] if len(player_specs) == 2 else ["strength"] if len(player_specs) == 3 else [],
            "final_remaining": [], "final_actions_taken": 0,
            "scores": [], "winners": [], "max_rounds": max_rounds,
            "action_count": 0, "last_action": None, "log": [],
            "rng": json.loads(json.dumps(random.Random(seed).getstate())),
        }
        seen = set()
        face_pending = False
        for spec in player_specs:
            if not isinstance(spec, dict):
                raise ValueError("Invalid player specification")
            pid = spec.get("id")
            if type(pid) not in (int, str) or pid in seen or pid == "":
                raise ValueError("Player IDs must be unique integers or nonempty strings")
            seen.add(pid)
            # 房间先选人物（不分黑白面）。引擎按两版中较低的开局资源起步，
            # 情报收集结束后再选面并补足差额。
            character = spec.get("hero_character")
            face_here = character is not None
            if face_here:
                if not isinstance(character, str) or character not in CHARACTERS:
                    raise ValueError("Unknown character")
                candidates = [hero for hero in CHARACTERS[character]["variants"].values()
                              if HEROES.get(hero, {}).get("available", True)]
                if not candidates:
                    raise ValueError("Unknown hero")
                hero_id = spec.get("hero") or candidates[0]
                if hero_id not in candidates:
                    hero_id = candidates[0]
                allocation = {key: min(self._hero_allocation(hero)[key] for hero in candidates)
                              for key in RESOURCE_KEYS}
                face_pending = True
            else:
                hero_id = spec.get("hero", next(iter(HEROES)))
                if self.rules['options'].get('solo'):
                    hero_id = HEROES.get(hero_id,{}).get('solo_replacement',hero_id)
                if not isinstance(hero_id, str) or hero_id not in HEROES or not HEROES[hero_id].get('available', True):
                    raise ValueError("Unknown hero")
                character = HEROES[hero_id]["character"]
                allocation = self._hero_allocation(hero_id)
            hero = HEROES[hero_id]
            p = {"id": pid, "name": str(spec.get("name", pid)), "hero": hero_id,
                 "hero_character": character, "face_chosen": not face_here, "face_resources": allocation,
                 "bot": bool(spec.get("bot", False)), "connected": bool(spec.get("connected", True)), "affection": 0,
                 "available": self.rules["initial_available"], "hand": [],
                 "offered": [], "researched": False, "achievements": [],
                 "earned_achievements": [], "played": [], "tiles": [],
                 "used": [], "passed": False, "retreat": 0, "reputation": 0,
                 "treasures": [], "tags": [], "hero_level": 1,
                 "developed": []}
            for key in RESOURCE_KEYS:
                p[key] = _integer(allocation.get(key, 0), "hero " + key)
            self.state["players"].append(p)
        self.state["face_pending"] = face_pending
        # One physical scan per deck entry; dedicated cards belong to heroes.
        self.state["deck"] = [key for key, card in self.cards.items() if self._card_in_deck(card)]
        self._shuffle(self.state["deck"])
        self.state["achievement_deck"] = [k for k,v in ACHIEVEMENTS.items() if not v.get("solo")]
        self._shuffle(self.state["achievement_deck"])
        for unused in range(min(3, len(self.state["achievement_deck"]))):
            self.state["public_achievements"].append(self.state["achievement_deck"].pop())
        for p in self.state["players"]:
            self._draw_achievement(p, 2)
            p["offered"] = self._draw(8)
            if p.get("face_chosen", True):
                self._apply_hero_start(p)
        self._make_board()
        self._setup_variants()
        from guild_clock import sync
        sync(self)

    def _core__hero_allocation(self, hero_id):
        if STARTING_RESOURCES:
            return STARTING_RESOURCES(hero_id)
        return {key: _integer(HEROES[hero_id].get(key, 0), "hero " + key) for key in RESOURCE_KEYS}

    def _core__apply_hero_start(self, p):
        allocation = self._hero_allocation(p["hero"])
        for key in RESOURCE_KEYS:
            p[key] = _integer(allocation.get(key, 0), "hero " + key)
        self._apply_hero_draws(p)

    def _core__apply_hero_draws(self, p):
        hero = HEROES[p["hero"]]
        p["hand"].extend(self._draw(hero.get("draw", 0)))
        self._draw_achievement(p, hero.get("draw_achievement", hero.get("initial_achievements", 0)))
        self._gain_tags(p, hero.get("tags", []))

    def _core__shuffle(self, items):
        rng = random.Random()
        rng.setstate(_tuples(self.state["rng"]))
        rng.shuffle(items)
        self.state["rng"] = json.loads(json.dumps(rng.getstate()))

    def _core__draw(self, count):
        count = _integer(count, "draw")
        result = []
        for unused in range(count):
            if not self.state["deck"]:
                self.state["deck"], self.state["discard"] = self.state["discard"], []
                self._shuffle(self.state["deck"])
            if not self.state["deck"]:
                break
            result.append(self.state["deck"].pop())
        return result

    def _core__draw_achievement(self, player, count):
        for unused in range(_integer(count, "draw_achievement")):
            if not self.state["achievement_deck"]:
                break
            player["achievements"].append(self.state["achievement_deck"].pop())

    def _core__log(self, message, player=None):
        self.state['log_serial'] = self.state.get('log_serial',0)+1
        self.state["log"].append({"id": self.state['log_serial'], "message": message, "round": self.state["round"],
                                  "player": None if player is None else player["id"]})
        del self.state["log"][:-120]

    def _core__player(self, player_id):
        for player in self.state["players"]:
            if type(player["id"]) is type(player_id) and player["id"] == player_id:
                return player
        raise ValueError("Unknown player")

    def _core__cell(self, tile_id):
        if not isinstance(tile_id, str):
            raise ValueError("tile must be a board cell ID")
        for cell in self.state["board"]:
            if cell["id"] == tile_id:
                return cell
        raise ValueError("Unknown board cell")

    def _core__neighbors(self, cell):
        positions = {(cell["q"] + dq, cell["r"] + dr) for dq, dr in DIRECTIONS}
        return [other for other in self.state["board"] if (other["q"], other["r"]) in positions]

    def _core__bases(self, player):
        return sum(cell["owner"] == player["id"] and cell["base"] for cell in self.state["board"])

    def _core__tags(self, player):
        tags = Counter(player.get("tags", []))
        for card in player["played"]:
            tags.update(self.cards[card].get("tags", []))
        for loot in player["tiles"]:
            tags.update(TILES[loot].get("tags", []))
        return tags

    def _core__stat(self, player, stat):
        if stat in ("tiles", "pieces"):
            return len(player["tiles"])
        if stat in ("played", "cards"):
            return len(player["played"])
        if stat == "bases":
            return self._bases(player)
        if stat == "controlled":
            return sum(c["owner"] == player["id"] for c in self.state["board"])
        if stat == "tags":
            return sum(self._tags(player).values())
        if stat == "heart":
            return player["affection"]
        if stat == "earned_achievements":
            return len(player["earned_achievements"])
        if stat == "civ":
            return self.state["civ"]
        if stat.startswith("tag:"):
            return self._tags(player)[stat[4:]]
        if stat not in player or type(player[stat]) is not int:
            raise ValueError("Unsupported requirement stat: " + stat)
        return player[stat]

    def _core__requirements(self, player, req, tag_discount=False):
        if not req:
            return True
        if "any" in req and not any(self._requirements(player, r, tag_discount) for r in req["any"]):
            return False
        if "all" in req and not all(self._requirements(player, r, tag_discount) for r in req["all"]):
            return False
        if "stat" in req and self._stat(player, req["stat"]) < req.get("value", 0):
            return False
        actual_tags = self._tags(player)
        shortage = {tag: max(0, amount - actual_tags[tag]) for tag, amount in req.get("tags", {}).items()}
        passive = HEROES[player["hero"]].get("passive", {})
        discount = passive.get("tag_discount", {"tags": passive.get("discount_tags", []),
                                                "amount": passive.get("requirement_tag_discount", 0)}) if tag_discount else {}
        if isinstance(discount, int):
            discount = {"tags": ["civ", "gold", "scrap"], "amount": discount}
        discountable = discount.get("tags", [])
        if any(amount for tag, amount in shortage.items() if tag not in discountable):
            return False
        if sum(shortage.values()) > discount.get("amount", 0):
            return False
        for key in ("heart", "affection", "pieces", "tiles", "civ", "bases", "cards", "played",
                    "gold", "strength", "pot", "gold_pro", "str_pro", "pot_pro", "controlled"):
            if key in req and self._stat(player, key) < req[key]:
                return False
        return True

    def _core__gain_tags(self, player, tags, store=True):
        if store:
            player["tags"].extend(tags)
        passive = HEROES[player["hero"]].get("passive", {})
        rewards = passive.get("on_tag_strength", {})
        if isinstance(rewards, int):
            rewards = {"scrap": rewards}
        player["strength"] += sum(rewards.get(tag, 0) for tag in tags)

    def _core__pay(self, player, costs, preview=False):
        for key, amount in costs.items():
            if key not in RESOURCE_KEYS:
                raise ValueError("Unsupported payment: " + key)
            _integer(amount, "cost")
            if player[key] < amount:
                raise ValueError("Not enough " + key)
        for key, amount in costs.items():
            player[key] -= amount

    def _core__effects(self, player, effects, action=None):
        action = action or {}
        if not isinstance(effects, dict):
            raise ValueError("Invalid content effect")
        self._pay(player, effects.get("costs", {}))
        if "discard_min" in effects or "discard_max" in effects:
            cards = action.get("cards", action.get("discard", []))
            self._check_cards(cards, player["hand"])
            if not effects.get("discard_min", 0) <= len(cards) <= effects.get("discard_max", len(cards)):
                raise ValueError("Choose the required number of cards to discard")
            for card in cards:
                player["hand"].remove(card)
                self.state["discard"].append(card)
            player["gold"] += len(cards) * effects.get("gold_per_discard", 0)
        for key in RESOURCE_KEYS:
            value = effects.get(key, 0)
            if type(value) is not int:
                raise ValueError("Invalid resource effect")
            # Explicit costs must be paid; an impossible on-play effect is
            # skipped (official Q&A), not silently converted to a partial loss.
            if player[key] + value >= 0:
                player[key] += value
        if self.state["phase"] != "final":
            self.state["civ"] = max(1, self.state["civ"] + effects.get("civ", 0))
            self.state["miasma"] = max(0, self.state["miasma"] + effects.get("miasma", 0))
        player["reputation"] += effects.get("reputation", 0)
        player["gold"] += effects.get("gold_per_played", 0) * len(player["played"])
        for scaled in effects.get("scaled", []):
            resource = scaled["resource"]
            value = self._stat(player, scaled['stat']) // max(1, scaled.get('per',1))
            value = value*scaled.get('multiplier',1)+scaled.get('offset',0)
            value = max(scaled.get('min',-10**9),min(value,scaled.get('max',scaled.get('cap',10**9))))
            if self.rules.get('options',{}).get('solo') and 'solo_max' in scaled:
                value = min(value,scaled['solo_max'])
            player[resource] = max(0,player.get(resource,0)+value)
        player["hand"].extend(self._draw(effects.get("draw", 0)))
        self._draw_achievement(player, effects.get("draw_achievement", 0))
        self._gain_tags(player, effects.get("tags", []))
        if effects.get("affection", 0) and player["affection"] < 5:
            self._develop(player, min(5 - player["affection"], effects["affection"]), action, free=True)
        if effects.get("choices"):
            options = effects["choices"]
            if "choice" not in action:
                raise ValueError("Unknown effect choice")
            choice = _integer(action["choice"], "choice")
            if choice >= len(options):
                raise ValueError("Unknown effect choice")
            self._effects(player, options[choice], action)
        if "civ_choice" in effects:
            if "choice" not in action:
                raise ValueError("Unknown civilization choice")
            choice = _integer(action["choice"], "choice")
            if choice >= len(effects["civ_choice"]):
                raise ValueError("Unknown civilization choice")
            self._effects(player, {"civ": effects["civ_choice"][choice]}, action)

    @staticmethod
    def _core__check_cards(cards, available):
        if not isinstance(cards, list) or any(type(card) is not int for card in cards):
            raise ValueError("cards must be a list of integer card IDs")
        if Counter(cards) - Counter(available):
            raise ValueError("Selected card copies are not available")

    @_localized
    def _core_apply(self, player_id, action_dict):
        """Apply one request atomically; malformed/illegal requests raise ValueError.

        A legal exploration that reveals an unaffordable tile is a successful
        request with outcome 'retreat'. It reveals the tile and consumes a turn.
        Validation errors, including invalid IDs and overspent strength, reveal
        nothing and do not change state or the random generator.
        """
        if not isinstance(action_dict, dict) or not isinstance(action_dict.get("type"), str):
            raise ValueError("Action must be a dictionary with a type")
        def private_keys(value):
            if isinstance(value,dict):
                return any(str(k).startswith('_') or private_keys(v) for k,v in value.items())
            return isinstance(value,list) and any(private_keys(v) for v in value)
        if private_keys(action_dict):
            raise ValueError('内部规则参数不能由玩家提交。')
        from guild_undo import record, restore
        if action_dict['type'] == 'undo':
            return restore(self, player_id, action_dict)
        trial = self.__class__.__new__(self.__class__)
        trial.cards = self.cards
        trial.state = deepcopy(self.state)
        trial.rules = deepcopy(self.rules)
        try:
            trial._apply(player_id, deepcopy(action_dict))
            trial.view(player_id)
        except ValueError as exc:
            raise ValueError(_zh(str(exc))) from None
        except (KeyError, TypeError, IndexError, OverflowError, AttributeError) as exc:
            raise ValueError("操作参数格式不正确。") from None
        before = self.state
        self.state = trial.state
        record(self, before, player_id, action_dict)
        from guild_clock import sync
        sync(self)
        return self.view(player_id)

    def _core__apply(self, player_id, action):
        p = self._player(player_id)
        phase = self.state["phase"]
        kind = action["type"]
        if phase == "finished":
            raise ValueError("The game is finished")
        # These rulebook conversions are free, not extra final-round actions.
        if kind == "exchange":
            amount = _integer(action.get("amount", 1), "amount", 1)
            self._pay(p, {"pot": amount})
            p["gold"] += amount * self.rules["exchange_rate"]
            self._log("%s将%s秘药兑换为%s金币。" % (p["name"], amount, amount * self.rules["exchange_rate"]), p)
            return
        if kind == "discard_achievement":
            achievement = action.get("id")
            if achievement not in p["achievements"]:
                raise ValueError("Achievement is not held")
            p["achievements"].remove(achievement)
            self.state["achievement_discard"].append(achievement)
            p["gold"] += self.rules["discard_achievement_gold"]
            self._log("%s弃置一张私人王权卡，获得%s金币。" % (p["name"], self.rules["discard_achievement_gold"]), p)
            return
        if kind == "research":
            if phase != "research" or p["researched"]:
                raise ValueError("Research is not available")
            cards = action.get("cards", [])
            self._check_cards(cards, p["offered"])
            self._pay(p, {"gold": len(cards) * self.rules["research_cost"]})
            p["hand"].extend(cards)
            remaining = Counter(p["offered"]) - Counter(cards)
            self.state["discard"].extend(remaining.elements())
            p["offered"] = []
            p["researched"] = True
            self._log("%s保留%s张情报卡。" % (p["name"], len(cards)), p)
            if all(other["researched"] for other in self.state["players"]):
                self.state["phase"] = "action"
                self.state["turn"] = self.state["start_player"]
            return
        if phase not in ("action", "final"):
            raise ValueError("Finish research first")
        index = self.state["turn"]
        if self.state["players"][index]["id"] != player_id or (p["passed"] and phase != "final"):
            raise ValueError("It is not this player's turn")
        outcome = "ok"
        if kind == "play":
            self._play(p, action)
        elif kind == "explore":
            outcome = self._explore(p, action)
        elif kind == "build":
            self._build(p, action.get("tile"))
        elif kind == "develop":
            self._develop(p, action.get("count", len(action.get("slots", [None]))), action)
        elif kind == "potion":
            self._potion(p, action)
        elif kind == "ability":
            ability = HEROES[p["hero"]].get("ability", {})
            if not ability or "ability" in p["used"]:
                raise ValueError("Hero ability is not available")
            self._effects(p, ability, action)
            p["used"].append("ability")
        elif kind == "card_action":
            card_id = _integer(action.get("card"), "card")
            if card_id not in p["played"] or not self.cards[card_id].get("action"):
                raise ValueError("Card has no available action")
            marker = "card:%s" % card_id
            if p["used"].count(marker) >= p["played"].count(card_id):
                raise ValueError("Card action already used this round")
            self._effects(p, self.cards[card_id]["action"], action)
            p["used"].append(marker)
        elif kind == "achievement":
            self._achievement(p, action)
        elif kind == "pass":
            p["passed"] = True
        else:
            raise ValueError("Unknown action type: " + kind)
        self.state["action_count"] += 1
        self.state["last_action"] = {"player": player_id, "type": kind, "outcome": outcome}
        if kind == "play":
            message = "%s打出了《%s》。" % (p["name"], self.cards[action["card"]].get("name", action["card"]))
        elif kind == "explore":
            result = {"explored": "探索成功", "retreat": "探索撤退", "hole": "发现深渊洞穴，获得额外行动"}[outcome]
            message = "%s在%s%s。" % (p["name"], action["tile"], result)
        elif kind == "build":
            message = "%s在%s建设据点。" % (p["name"], action["tile"])
        elif kind == "achievement":
            message = "%s完成了%s王权《%s》。" % (p["name"], "公开" if action.get("public") else "私人", ACHIEVEMENTS[action["id"]].get("name", action["id"]))
        else:
            message = "%s：%s。" % (p["name"], {"develop": "完成发展", "potion": "使用秘药行动",
                                                     "ability": "使用看板娘能力", "card_action": "使用卡牌特别行动", "pass": "休店"}[kind])
        self._log(message, p)
        if phase == "final":
            if outcome == "hole":
                return
            self.state["final_remaining"][index] -= 1
            if kind == "pass":
                self.state["final_remaining"][index] = 0
            self.state["final_actions_taken"] += 1
            if not any(self.state["final_remaining"]):
                self._finish()
            else:
                self._next_turn(index, final=True)
        elif outcome == "hole":
            # Common exploration of a hole grants the current player another
            # turn; endgame is checked after that complete turn sequence.
            pass
        elif self.state["miasma"] <= self.state["civ"] + 1:
            self._begin_final(index, "tracks")
        elif all(other["passed"] for other in self.state["players"]):
            if self.state["max_rounds"] and self.state["round"] >= self.state["max_rounds"]:
                self._begin_final(index, "round_limit")
            else:
                self._season()
        else:
            self._next_turn(index)

    def _core__play(self, player, action, free=False):
        card_id = _integer(action.get("card"), "card")
        if card_id not in player["hand"] or card_id not in self.cards:
            raise ValueError("Card is not in hand")
        card = self.cards[card_id]
        strength = _integer(action.get("strength", 0), "strength")
        if strength and (free or not card.get("can_trans", False)):
            raise ValueError("This card cannot use strength for its gold price")
        if not self._requirements(player, card.get("requirements", {}), tag_discount=True):
            raise ValueError("Card requirements are not met")
        consume = _integer(card.get("consume_piece", 0), "consume_piece")
        if len(player["tiles"]) < consume:
            raise ValueError("Not enough loot tiles to consume")
        pieces = action.get("pieces", player["tiles"][:consume])
        if not isinstance(pieces, list) or len(pieces) != consume or Counter(pieces) - Counter(player["tiles"]):
            raise ValueError("Choose the required held loot tiles")
        price = 0 if free else max(0, card.get("price", 0) - 5 * strength)
        self._pay(player, {"gold": price, "strength": strength})
        self._pay(player, card.get("costs", {}))
        for piece in pieces:
            player["tiles"].remove(piece)
        player["hand"].remove(card_id)
        # Tags on played cards remain in the tableau, so do not store twice.
        original_civ = self.state["civ"]
        player["played"].append(card_id)
        self._gain_tags(player, card.get("tags", []), store=False)
        effects = dict(card)
        effects.pop("costs", None)
        effects.pop("tags", None)
        self._effects(player, effects, action)
        for condition in card.get("conditional", []):
            if (condition.get("civ_min", 1) <= original_civ <= condition.get("civ_max", original_civ)
                    and self._requirements(player, condition.get("requirements", {}))):
                self._effects(player, condition.get("effect", {}), action)

    def _core_can_explore(self, player_id, tile_id, allow_hole=False):
        """Read-only topology/availability helper; does not inspect hidden loot."""
        try:
            p, cell = self._player(player_id), self._cell(tile_id)
        except ValueError:
            return False
        border = max(abs(cell["q"]), abs(cell["r"]), abs(cell["q"] + cell["r"])) == 3
        adjacent = any(n["owner"] == player_id for n in self._neighbors(cell))
        hole = cell["revealed"] and TILES[cell["loot"]].get("ishole", False)
        return cell["owner"] is None and not hole and p["available"] > 0 and (border or adjacent)

    @_localized
    def _core_explore_preview(self, player_id, tile_id, strength=0):
        p, cell = self._player(player_id), self._cell(tile_id)
        strength = _integer(strength, "strength")
        if strength > p["strength"]:
            raise ValueError("Not enough strength")
        neighbor_stars = sum(self._visible_stars(n) for n in self._neighbors(cell) if n["owner"] is None)
        stars = self._visible_stars(cell)
        uncertain = not cell["revealed"]
        possible = [tile.get("star", 0) for tile in TILES.values()]
        low = min(possible) if uncertain else stars
        high = max(possible) if uncertain else stars
        cost = lambda s: max(0, max(10, 5 * (s + neighbor_stars)) - 5 * strength)
        return {"eligible": self.can_explore(player_id, tile_id), "cost": cost(stars),
                "min_cost": cost(low), "max_cost": cost(high), "uncertain": uncertain,
                "stars": stars, "neighbor_stars": neighbor_stars, "strength": strength}

    def _core__visible_stars(self, cell):
        if cell["owner"] is not None:
            return 0
        if cell["revealed"]:
            return TILES[cell["loot"]].get("star", 0)
        return 3 if cell["q"] == cell["r"] == 0 else 1

    def _core__explore(self, player, action):
        cell = self._cell(action.get("tile"))
        strength = _integer(action.get("strength", 0), "strength")
        if not self.can_explore(player["id"], cell["id"]):
            raise ValueError("Explore the border or a cell next to your adventurer")
        if strength > player["strength"]:
            raise ValueError("Not enough strength")
        cell["revealed"] = True
        if TILES[cell["loot"]].get("ishole"):
            return "hole"
        cost = self.explore_preview(player["id"], cell["id"], strength)["cost"]
        if player["gold"] < cost:
            player["retreat"] += self.rules["retreat_penalty"]
            if cell["q"] == cell["r"] == 0:
                cell["revealed"] = False
            return "retreat"
        self._pay(player, {"gold": cost, "strength": strength})
        player["available"] -= 1
        cell["owner"] = player["id"]
        self._take_loot(player, cell["loot"], action)
        for neighbor in self._neighbors(cell):
            if neighbor["base"] and neighbor["owner"] is not None:
                self._player(neighbor["owner"])["pot"] += 1
                player["pot"] += 1
        return "explored"

    def _core__take_loot(self, player, loot_id, action=None):
        loot = TILES[loot_id]
        player["tiles"].append(loot_id)
        effects = dict(loot)
        effects.pop("tags", None)
        self._effects(player, effects, action)
        self._gain_tags(player, loot.get("tags", []), store=False)
        if self.state["phase"] != "final":
            self.state["miasma"] = max(0, self.state["miasma"] - loot.get("star", 0))
        if loot.get("treasure") and self.state["treasure_pool"]:
            choice = (action or {}).get("treasure", self.state["treasure_pool"][0])
            if choice not in self.state["treasure_pool"]:
                raise ValueError("Treasure is unavailable")
            self.state["treasure_pool"].remove(choice)
            player["treasures"].append(choice)
            self._effects(player, self.rules["treasures"][choice], action)

    @_localized
    def _core_build_cost(self, player_id, tile_id):
        p, cell = self._player(player_id), self._cell(tile_id)
        if cell["owner"] != p["id"] or cell["base"]:
            raise ValueError("Build on your occupied cell without a base")
        return self.rules["build_cost"] + self.rules["adjacent_base_cost"] * sum(n["base"] for n in self._neighbors(cell))

    def _core__build(self, player, tile_id, free=False):
        cost = self.build_cost(player["id"], tile_id)
        self._pay(player, {"gold": cost - self.rules["build_cost"] if free else cost})
        self._cell(tile_id)["base"] = True

    def _core__develop(self, player, count, action, free=False):
        count = _integer(count, "count", 1)
        if player["affection"] + count > 5:
            raise ValueError("Affection cannot exceed five")
        slots = self.rules["development_slots"]
        selected = action.get("slots")
        if free and selected is None:
            raise ValueError("Choose an affection slot")
        if isinstance(selected, list):
            selected = ["territory" if slot == "tiles" else slot for slot in selected]
        if selected is None:
            selected = []
            budget = {key: player[key] for key in RESOURCE_KEYS}
            for key, definition in slots.items():
                if key in player["developed"]:
                    continue
                costs = definition.get("costs", {})
                if free or (self._requirements(player, definition.get("requirements", {}))
                            and all(budget[k] >= v for k, v in costs.items())):
                    selected.append(key)
                    if not free:
                        for k, v in costs.items():
                            budget[k] -= v
                if len(selected) == count:
                    break
        if not isinstance(selected, list) or len(selected) != count or any(not isinstance(key, str) for key in selected):
            raise ValueError("Select one available development slot per affection")
        if len(set(selected)) != count or any(key not in slots or key in player["developed"] for key in selected):
            raise ValueError("Development slots must be unused and distinct")
        costs = Counter()
        for key in selected:
            if not free and not self._requirements(player, slots[key].get("requirements", {})):
                raise ValueError("Development slot requirements are not met")
            if not free:
                costs.update(slots[key].get("costs", {}))
        self._pay(player, costs)
        # All development draws precede either rank upgrade (official Q&A).
        player["hand"].extend(self._draw(count))
        for key in selected:
            player["developed"].append(key)
            player["affection"] += 1
            player["available"] += 1
            passive = HEROES[player["hero"]].get("passive", {})
            player["strength"] += passive.get("on_affection_strength", 0)
            level = {2: 2, 5: 3}.get(player["affection"])
            if level:
                player["hero_level"] = level
                upgrade = HEROES[player["hero"]].get("upgrade%s" % level, {})
                choice_action = dict(action)
                choices = action.get("choices", {})
                if str(level) in choices:
                    choice_action["choice"] = choices[str(level)]
                self._effects(player, upgrade, choice_action)
                if upgrade.get("claim_hidden_star") is not None or upgrade.get("claim_hidden_tile"):
                    target = action.get("tile", action.get("target"))
                    options = [c for c in self.state["board"] if not c["revealed"] and c["owner"] is None
                               and not c["q"] == c["r"] == 0]
                    if options:
                        if target is None:
                            raise ValueError("Choose a concealed ordinary tile")
                        cell = self._cell(target)
                        if cell not in options:
                            raise ValueError("Choose a concealed ordinary tile")
                        self._take_loot(player, cell["loot"], action)
                        ordinary = [key for key, t in TILES.items() if not t.get("boss") and key != "boss" and t.get("image") != 18]
                        self._shuffle(ordinary)
                        cell["loot"] = ordinary[0]
                if "claim_achievement_discount" in upgrade or "achievement_discount" in upgrade:
                    target = action.get("achievement")
                    if target is not None:
                        claim = dict(target) if isinstance(target, dict) else {"id": target, "public": action.get("public", False)}
                        self._achievement(player, claim, discount=upgrade.get("claim_achievement_discount", upgrade.get("achievement_discount", 0)))

    def _core__potion(self, player, action):
        from guild_potions import use_error
        error = use_error(self, player, action)
        if error:
            raise ValueError(error)
        option = action.get("option")
        potion = POTIONS[option]
        target = action.get("target")
        effect = potion.get("effect", {})
        self._pay(player, {"pot": potion.get("cost", 0)})
        if option == "build" or effect.get("build"):
            self._build(player, target, free=True)
        elif option == "free_card" or effect.get("free_card"):
            target_action = {key: deepcopy(value) for key, value in action.items()
                             if key not in ("type", "option", "target")}
            target_action.update(dict(target) if isinstance(target, dict) else {"card": target})
            self._play(player, target_action, free=True)
        self._effects(player, effect, action)
        self.state["potions_used"].append(option)

    def _core__achievement_payment(self, player, action, discount=0):
        aid = action.get("id")
        public = action.get("public", False)
        if type(public) is not bool or not isinstance(aid, str) or aid not in ACHIEVEMENTS:
            raise ValueError("Unknown achievement")
        source = self.state["public_achievements"] if public else player["achievements"]
        if aid not in source:
            raise ValueError("Achievement is unavailable")
        card = ACHIEVEMENTS[aid]
        if card.get("solo"):
            if not self.rules["options"].get("solo") or not public:
                raise ValueError("这项单人王权已经达成或未开放。")
            if not self._requirements(player, card.get("requirements", {})):
                raise ValueError("未满足单人王权条件。")
            cost = max(0, card["price"] - discount)
            strength = max(0, (cost - player["gold"] + 4) // 5) if card.get("can_trans") else 0
            return (dict(gold=max(0, cost - 5 * strength), strength=strength),)
        if not self._requirements(player, card.get("requirement", {})) or not self._requirements(player, card.get("requirements", {})):
            raise ValueError("Achievement requirements are not met")
        strength = _integer(action.get("strength", 0), "strength")
        if strength and not (card.get("can_trans", False) or
                             self._has_passive(player, 'strength_as_gold')):
            raise ValueError("This card cannot use strength for its gold price")
        maximum = (max(0,card.get('price',0)-discount)+4)//5
        if strength > maximum:
            raise ValueError('力量折抵超过费用上限，本次最多使用%s点力量。' % maximum)
        return (dict(gold=max(0, card.get("price", 0) - discount - 5 * strength), strength=strength),
                card.get("costs", {}))

    def _core__achievement(self, player, action, discount=0):
        for costs in self._achievement_payment(player, action, discount):
            self._pay(player, costs)
        aid = action["id"]
        public = action.get("public", False)
        source = self.state["public_achievements"] if public else player["achievements"]
        card = ACHIEVEMENTS[aid]
        source.remove(aid)
        player["earned_achievements"].append(aid)
        player["reputation"] += int(public)
        self._effects(player, card.get("effect", {}), action)

    def _core__next_turn(self, index, final=False):
        players = self.state["players"]
        for distance in range(1, len(players) + 1):
            candidate = (index + distance) % len(players)
            eligible = self.state["final_remaining"][candidate] > 0 if final else not players[candidate]["passed"]
            if eligible:
                self.state["turn"] = candidate
                return
        raise ValueError("No next player")

    def _core__season(self):
        season = self.state["season"]
        for p in self.state["players"]:
            for resource, production in (("gold", "gold_pro"), ("strength", "str_pro"), ("pot", "pot_pro")):
                p[resource] += p[production]
            if season == 0:
                p["strength"] += 1
            elif season == 1:
                p["pot"] += 1
            elif season == 2:
                p["gold"] += 5
            p["used"] = []
            p["passed"] = False
            p["researched"] = False
            p["offered"] = self._draw(4)
        self.state["potions_used"] = []
        self.state["round"] += 1
        self.state["season"] = (season + 1) % 4
        self.state["start_player"] = (self.state["start_player"] + 1) % len(self.state["players"])
        self.state["turn"] = self.state["start_player"]
        self.state["phase"] = "research"
        self._log("所有玩家完成生产，进入第%s轮情报收集。" % self.state["round"])

    def _core__begin_final(self, index, reason):
        self.state["phase"] = "final"
        self.state["final_reason"] = reason
        self.state["final_remaining"] = [2] * len(self.state["players"])
        for player in self.state["players"]:
            player["passed"] = False
            payout = min(20, player["gold_pro"])
            player["gold"] += payout
            player["gold_pro"] -= payout
        self._next_turn(index, final=True)
        self._log("文明与瘴气接近，进入终局：减少至多20金币产能并取得等量金币，每人最多两次行动。")

    def _core__points(self, player, item):
        points = item.get("point", 0)
        scoring = item.get("scoring", [])
        if isinstance(scoring, dict):
            scoring = [scoring]
        for rule in scoring:
            earned = self._stat(player, rule["stat"]) // max(1, rule.get("per", 1)) * rule.get("point", 1)
            points += min(earned, rule.get("max", earned))
        points += sum(self._tags(player)[tag] * value for tag, value in item.get("point_per_tag", {}).items())
        return points

    @_localized
    def _core_score_breakdown(self, player_id):
        p = self._player(player_id)
        grid = sum(min(3, 4 - max(abs(c["q"]), abs(c["r"]), abs(c["q"] + c["r"]))) * (2 if c["base"] else 1)
                   for c in self.state["board"] if c["owner"] == player_id)
        hero = HEROES[p["hero"]]
        points = hero.get("points", 0) if p["hero_level"] >= 3 else 0
        return {"hero": points, "grid": grid,
                "loot": sum(self._points(p, TILES[key]) for key in p["tiles"]),
                "cards": sum(self._points(p, self.cards[key]) for key in p["played"]),
                "achievements": sum(self._points(p, ACHIEVEMENTS[key]) for key in p["earned_achievements"]),
                "reputation": p["reputation"], "treasures": sum(self.rules["treasures"][key]["point"] for key in p["treasures"]), "retreat": -p["retreat"]}

    def _core__finish(self):
        self.state["phase"] = "finished"
        rows = []
        for p in self.state["players"]:
            breakdown = self.score_breakdown(p["id"])
            rows.append({"id": p["id"], "name": p["name"], "score": sum(breakdown.values()),
                         "total": sum(breakdown.values()), "breakdown": breakdown,
                         "bases": self._bases(p),
                         "adventurers": sum(c["owner"] == p["id"] for c in self.state["board"]),
                         "cardpoints": breakdown["cards"], "card_count": len(p["played"])})
        key = lambda row: (row["score"], row["bases"], row["adventurers"], row["card_count"])
        rows.sort(key=key, reverse=True)
        previous = None
        for i, row in enumerate(rows):
            if previous is None or key(row) != previous:
                rank = i + 1
            row["rank"] = rank
            previous = key(row)
        self.state["scores"] = rows
        self.state["winners"] = [row["id"] for row in rows if row["rank"] == 1]
        self._log("对局结束，已结算最终分数与排名。")

    @_localized
    def _core_view(self, player_id=None, reveal=False):
        """Detached snapshot.

        Spectators never receive any player's private cards while ``reveal`` is
        false. The durable replay recorder passes ``reveal=True`` so the
        read-only archive can show every seat's hand, board and developments.
        """
        if player_id is not None:
            self._player(player_id)
        view = {key: deepcopy(value) for key, value in self.state.items()
                if key not in ("rng", "deck", "discard", "achievement_deck", "achievement_discard", "_clock")}
        from guild_clock import snapshot
        view['clock'] = snapshot(self)
        from guild_undo import available
        can_undo = available(self, player_id)
        view['undo'] = dict(available=can_undo,
                            id=self._undo_checkpoint['id'] if can_undo else None)
        view["rules"] = deepcopy(self.rules)
        view["treasures_available"] = [dict(deepcopy(self.rules["treasures"][key]), id=key) for key in self.state["treasure_pool"]]
        for player in view["players"]:
            player["developed_slots"] = player["developed"][:]
            player["hand_count"] = len(player["hand"])
            player["offered_count"] = len(player["offered"])
            player["achievement_count"] = len(player["achievements"])
            player["score_breakdown"] = self.score_breakdown(player["id"])
            player["score"] = sum(player["score_breakdown"].values())
            player["tag_counts"] = dict(self._tags(player))
            if not reveal and player["id"] != player_id:
                for key in ("hand", "offered", "achievements"):
                    player.pop(key)
        if player_id is not None:
            seat = self._player(player_id)
            for slot in view.get("quests", []):
                if isinstance(slot, dict) and not slot.get("done"):
                    slot["ready"] = bool(self._quest_met(seat, int(slot.get("card", 0))))
            can_show_actions = not seat.get("passed") and self.state["phase"] in ("action", "final")
            if can_show_actions:
                from guild_action_previews import achievement_previews
                quotes = achievement_previews(self, seat)
                view["hints"] = self._hints(seat, quotes)
                if self.state["players"][self.state["turn"]]["id"] == player_id and not self.state.get("pending"):
                    current = next(player for player in view["players"] if player["id"] == player_id)
                    current["action_previews"] = {"achievements": quotes}
            else:
                view["hints"] = {}
        for cell in view["board"]:
            cell["point"] = min(3, 4 - max(abs(cell["q"]), abs(cell["r"]), abs(cell["q"] + cell["r"])))
            if cell["revealed"]:
                tile = TILES[cell["loot"]]
                cell["star"] = tile.get("star", 0)
                cell["image"] = tile.get("image", 0)
                cell["name"] = tile.get("name", cell["loot"])
            else:
                cell.pop("loot")
                cell["image"] = 17 if cell["q"] == cell["r"] == 0 else 2
        return view

    def _core__hints(self, player, achievement_quotes):
        """Read-only reminder list: what this seat could still do right now."""
        hints = {}
        claimable = []
        for offers in achievement_quotes.values():
            claimable.extend(aid for aid, payments in offers.items()
                             if any(not quote.get("error") for quote in payments))
        if claimable:
            hints["achievements"] = claimable
        slots = self.rules["development_slots"]
        developable = [key for key in slots if key not in player["developed"]
                       and self._requirements(player, slots[key].get("requirements", {}))
                       and self._affordable(player, slots[key].get("costs", {}))]
        if developable and player["affection"] < 5:
            hints["develop"] = developable
        ability = HEROES.get(player["hero"], {}).get("ability", {})
        if ability and "ability" not in player["used"] and player["hero_level"] <= ability.get("max_level", 3):
            hints["ability"] = True
        card_actions = [i for i, card, meta in self._active_cards(player)
                        if card.get("available", False) and card.get("action") and meta.get("used_round") != self.state["round"]
                        and self._requirements(player, card["action"].get("requirements", {}))
                        and len(self.state["players"]) >= card["action"].get("min_players", 1)]
        if card_actions:
            hints["card_actions"] = len(card_actions)
        acts = []
        options = self.rules["options"]
        if options.get("solo") and self.state.get("mercenary_supply") and self._affordable(player, {"gold": 15}):
            acts.append("hire")
        if options.get("monster_quests"):
            season = (self.state["season"] + 1) % 4
            supply = self.state.get("monster_supply", [])
            if season < len(supply) and supply[season] and self._affordable(player, {"strength": 2 if season < 2 else 3}):
                acts.append("monster_hunt")
        if options.get("scouts"):
            ways = ["gold"] + (["strength"] if len(self.state["players"]) >= 4 else [])
            if self._scout_targets(player) and any(kind not in self.state["scouts_used"] and self._affordable(player, {"gold": 3} if kind == "gold" else {"strength": 1}) for kind in ways):
                acts.append("scout")
        if options.get("forest"):
            used = self.state.setdefault("forest_used", [])
            if any(cell["revealed"] and cell["owner"] is None and not self._tile_locked(cell) and TILES[cell["loot"]].get("ishole")
                   and any(n["owner"] == player["id"] for n in self._neighbors(cell)) for cell in self.state["board"]):
                if ("strength" not in used and self._affordable(player, {"strength": 2})) or ("festival" not in used and player.get("festival_tokens", 0) >= 1):
                    acts.append("forest_purify")
        if options.get("dragon"):
            dragon = self.state.get("dragon", {})
            if dragon.get("active"):
                cell = self._cell(dragon["tile"])
                if any(n["owner"] == player["id"] for n in self._neighbors(cell)):
                    cost = 5 * (3 + sum(self._visible_stars(n) for n in self._neighbors(cell)))
                    if player["gold"] + 5 * player["strength"] >= cost:
                        acts.append("dragon_hunt")
        if acts:
            hints["expansions"] = acts
        potions = []
        from guild_potions import use_error
        for key in POTIONS:
            if not use_error(self, player, {"type": "potion", "option": key}):
                potions.append(key)
        if potions:
            hints["potions"] = potions
        return hints

    def _core_replay_catalog(self):
        """Compact, JSON-safe lookup tables for the read-only replay viewer.

        The archive page has no access to Ren'Py or the game content modules, so
        every id stored in a snapshot is paired with a display name, the score
        fields it prints and a portrait URL under the replay website.
        """
        numeric = ("gold", "strength", "pot", "gold_pro", "str_pro", "pot_pro", "civ", "point", "draw", "affection")
        cards = {}
        for key, card in self.cards.items():
            entry = {"name": card.get("name", str(key)), "price": card.get("price", 0),
                     "kind": card.get("kind", "event"), "tags": list(card.get("tags", [])),
                     "image": card.get("image", key)}
            entry.update({field: card[field] for field in numeric if card.get(field)})
            cards[str(key)] = entry
        tiles = {key: {"name": tile.get("name", key), "star": tile.get("star", 0),
                       "point": tile.get("point", 0), "image": tile.get("image", 0),
                       "art": "/assets/tiles/%s.png" % key}
                 for key, tile in TILES.items()}
        achievements = {key: {"name": item.get("name", key), "point": item.get("point", 0),
                              "image": item.get("image", 0)}
                        for key, item in ACHIEVEMENTS.items()}
        heroes = {}
        for key, hero in HEROES.items():
            image = hero.get("image", 0)
            heroes[key] = {"name": hero.get("name", key), "subtitle": hero.get("subtitle", ""),
                           "character": hero.get("character", key), "variant": hero.get("variant", "white"),
                           "points": hero.get("points", 0), "images": list(hero.get("images", [])),
                           "description": hero.get("description", ""),
                           "portrait": "/assets/portraits/%s.png" % key}
        return {"cards": cards, "tiles": tiles, "achievements": achievements, "heroes": heroes,
                "slots": {key: {"name": DEVELOPMENT_SLOT_LABELS.get(key, key)} for key in self.rules["development_slots"]},
                "treasures": {key: {"name": data.get("name", key), "point": data.get("point", 0)}
                              for key, data in self.rules["treasures"].items()},
                "tags": dict(TAG_NAMES)}

    def _core_export(self):
        """Private save data; never send this to remote players or spectators."""
        return {"version": 1, "card_step_schema": _content.CARD_STEP_SCHEMA,
                "state": deepcopy(self.state), "rules": deepcopy(self.rules)}

    @classmethod
    @_localized
    def _core_restore(cls, data):
        """Restore a trusted private save, including its deterministic RNG state."""
        try:
            if isinstance(data, str):
                data = json.loads(data)
            if not isinstance(data, dict) or data.get("version") != 1:
                raise ValueError("Unsupported save version")
            obj = cls.__new__(cls)
            obj.state = deepcopy(data["state"])
            obj.rules = deepcopy(DEFAULT_RULES)
            obj.rules.update(deepcopy(data.get("rules", {})))
            obj.cards = _content.cards_for_mode(CARDS, obj.rules.get("options", {}))
            if obj.state["phase"] not in ("face", "draft", "research", "action", "final", "finished"):
                raise ValueError("Invalid saved phase")
            if not 1 <= len(obj.state["players"]) <= 5:
                raise ValueError("Invalid saved game size")
            from guild_modes import board_layout
            cells, big = board_layout(obj.rules.get("options", {}), len(obj.state["players"]))
            if len(obj.state["board"]) != len(cells):
                raise ValueError("Invalid saved board")
            if not 0 <= obj.state["turn"] < len(obj.state["players"]):
                raise ValueError("Invalid saved turn")
            if data.get("card_step_schema", 1) < _content.CARD_STEP_SCHEMA:
                _content.upgrade_saved_card_steps(obj.state, obj.cards)
            rng = random.Random()
            rng.setstate(_tuples(obj.state["rng"]))
            json.dumps(obj.state, allow_nan=False)
            obj.view()
            return obj
        except (KeyError, TypeError, IndexError, OverflowError, AttributeError) as exc:
            raise ValueError("Invalid saved game: %s" % exc) from None

    def _core_bot_action(self, player_id):
        """Internal deterministic simulation policy, with no hidden-map lookahead.

        The caller explicitly requests each step; this never schedules a bot,
        replaces a human, mutates state, or exposes an AI player in the UI.
        """
        p = self._player(player_id)
        if self.state["phase"] == "finished":
            raise ValueError("The game is finished")
        if self.state['phase'] == 'face':
            from guild_face_select import auto_action
            return auto_action(self, p)
        if self.state['phase'] == 'draft' and not self.state.get('pending'):
            if p['draft_choice'] is not None:
                raise ValueError('请等待其他玩家完成轮抽。')
            return dict(type='draft_pick', draft_step=self.state['draft_step'], index=0)
        if self.state["phase"] == "research":
            if p["researched"]:
                raise ValueError("Player already researched")
            # Reserve enough cash to actually develop/explore after buying.
            budget = max(0, p["gold"] - 20)
            wanted = []
            ranked = sorted(p["offered"], key=lambda c: (
                self.cards[c].get("gold_pro", 0) * 4 + self.cards[c].get("civ", 0) * 5
                + self.cards[c].get("pot_pro", 0) * 3 + self.cards[c].get("gold", 0)
                - self.cards[c].get("price", 0) / 3), reverse=True)
            for card in ranked[:2]:
                if budget >= self.rules["research_cost"] and len(p["hand"]) + len(wanted) < 8:
                    wanted.append(card)
                    budget -= self.rules["research_cost"]
            return {"type": "research", "cards": wanted}
        if self.state["players"][self.state["turn"]]["id"] != player_id:
            raise ValueError("It is not this player's turn")
        candidates = []
        final = self.state["phase"] == "final"
        def offer(value, action):
            # Internal simulations choose explicitly using public information.
            action = dict(action)
            action["choice"] = 1 if len(HEROES[p["hero"]].get("upgrade3", {}).get("choices", [])) > 1 else 0
            action["choices"] = {"3": action["choice"]}
            if action["type"] in ("play", "potion"):
                cid = action.get("card", action.get("target") if action.get("option") == "free_card" else None)
                if type(cid) is int and cid in self.cards and self.cards[cid].get("affection") and p["affection"] < 5:
                    action["slots"] = [key for key in self.rules["development_slots"] if key not in p["developed"]][:self.cards[cid]["affection"]]
                    if action.get("option") == "free_card":
                        action["target"] = {"card": cid, "slots": action["slots"], "choice": action["choice"]}
            if p["affection"] == 4 and HEROES[p["hero"]].get("upgrade3", {}).get("claim_hidden_star"):
                targets = [c["id"] for c in self.state["board"] if not c["revealed"] and c["owner"] is None and c["id"] != "0,0"]
                if targets and action["type"] in ("develop", "play"):
                    action["tile"] = targets[0]
            candidates.append((value, len(candidates), action))
        for aid in p["achievements"]:
            offer(40 if final else 12, {"type": "achievement", "id": aid})
        for aid in self.state["public_achievements"]:
            offer(45 if final else 14, {"type": "achievement", "id": aid, "public": True})
        for cid in set(p["hand"]):
            card = self.cards[cid]
            value = 3 + card.get("gold_pro", 0) * (1 if final else 6) + card.get("pot_pro", 0) * 5
            value += card.get("civ", 0) * 9 + card.get("point", 0) * (6 if final else 1)
            value += card.get("gold", 0) / 2 + card.get("draw", 0) - card.get("price", 0) / 5
            spent = min(p["strength"], (card.get("price", 0) + 4) // 5) if card.get("can_trans") else 0
            offer(value, {"type": "play", "card": cid, "strength": spent})
            if p["pot"] >= 3:
                offer(value + card.get("price", 0) / 4, {"type": "potion", "option": "free_card", "target": cid})
        for cell in self.state["board"]:
            if self.can_explore(player_id, cell["id"]):
                initial = self.explore_preview(player_id, cell["id"])
                spent = min(p["strength"], max(0, initial["stars"] + initial["neighbor_stars"] - 2))
                preview = self.explore_preview(player_id, cell["id"], spent)
                if p["gold"] >= preview["max_cost"]:
                    star = preview["stars"]
                    offer(26 + star * 3 - preview["cost"] / 8, {"type": "explore", "tile": cell["id"], "strength": spent})
            if cell["owner"] == player_id and not cell["base"]:
                offer(25 if final else 5, {"type": "build", "tile": cell["id"]})
                offer(28 if final else 8, {"type": "potion", "option": "build", "target": cell["id"]})
        if p["affection"] < 5:
            offer(32 if p["available"] == 0 else 9, {"type": "develop"})
        offer(36 if p["available"] == 0 else 16, {"type": "potion", "option": "knowledge"})
        if p["gold"] < 25:
            offer(35, {"type": "potion", "option": "gold"})
        if p["strength"] < 3:
            offer(10, {"type": "potion", "option": "strength"})
            offer(8, {"type": "potion", "option": "power"})
        ability = HEROES[p["hero"]].get("ability", {})
        ability_action = {"type": "ability"}
        if ability.get("discard_min"):
            ability_action["cards"] = p["hand"][:ability["discard_min"]]
        offer(7, ability_action)
        for cid in set(p["played"]):
            offer(8, {"type": "card_action", "card": cid})
        # Trial validation never touches the real state or observes concealed
        # exploration outcomes: only conservatively affordable explores enter.
        for unused, order, action in sorted(candidates, key=lambda row: (-row[0], row[1])):
            trial = self.__class__.__new__(self.__class__)
            trial.cards = self.cards
            trial.state, trial.rules = deepcopy(self.state), deepcopy(self.rules)
            try:
                trial._apply(player_id, deepcopy(action))
                return action
            except (ValueError, KeyError, TypeError, IndexError):
                continue
        return {"type": "pass"}

    def _feedback(self, kind, message, p):
        serial = self.state.get('feedback', {}).get('id', 0) + 1
        self.state['feedback'] = dict(id=serial, kind=kind, message=message, player=p['id'])

    def _sell(self, p, action):
        pending = self.state.get('pending')
        if action['type'] == 'sell_event':
            card = action.get('card')
            if type(card) is not int or card not in p['hand']:
                raise ValueError('只能售卖自己手中的事件卡。')
            task = pending['task'] if pending and pending['player'] == p['id'] else {}
            step = task.get('step', {})
            if step.get('op') == 'play_payment' and step.get('card') == card and p['hand'].count(card) == 1:
                raise ValueError('这张卡已进入出牌结算，不能同时售卖；可以卖其他手牌。')
            p['hand'].remove(card)
            if not self.cards[card].get('special'):self.state['discard'].append(card)
            p['gold'] += 1
            message = '%s售卖一张事件卡，获得1金币（不消耗行动）。' % p['name']
            self._log(message, p)
        else:
            self._core__apply(p['id'], action)
            message = '%s售卖一张王权卡，获得%s金币（不消耗行动）。' % (p['name'],self.rules['discard_achievement_gold'])
        self._feedback('coin', message, p)
        # Hand-index prompts must be regenerated after a sale. Never replay
        # reveal/payment steps: that could change the hidden-board context.
        if pending and pending['player'] == p['id'] and pending['task']['step']['op'] in (
                'discard_draw', 'discard_gain', 'play_facedown', 'play', 'achievement'):
            self.state['pending'] = None
            self.state['effects'].insert(0, pending['task'])
            self._drain_effects()
            self._complete_action_frame()

    def __init__(self, *args, **kwargs):
        self._core___init__(*args, **kwargs)
        self._resolution_init()
        for p in self.state['players']:
            if p.get('face_chosen', True):
                self._apply_hero_initials(p)
        self._drain_effects()

    def _apply_hero_initials(self, p):
        """角色专属的开局解锁与开场效果；选面之后才执行。"""
        hero = HEROES[p['hero']]
        # Initial unlocks use normal affection rewards after the effect
        # queue is ready. Their bonus cards never enter the setup draft.
        if hero.get('initial_development'):
            self._develop(p,1,dict(slots=[hero['initial_development']]),free=True)
        if hero.get('initial_special'):
            cards = [c for c,d in self.cards.items() if d['name']==hero['initial_special'] and d.get('special')]
            if not cards:
                raise ValueError('缺少角色专属事件卡。')
            p['hand'].append(cards[0])
        self._enqueue(p,hero.get('initial_steps',[]),dict(player=p['id'],hero=p['hero']))

    def _begin_action_phase(self):
        self._full__begin_action_phase()
        if self.state['round']==1 and self.rules['options']['prologue']:
            players=self.state['players'];start=self.state['start_player']
            for other in players[start:]+players[:start]:
                if other['prologue_offered']: self._enqueue(other,[dict(op='prologue_pick')])
            self._drain_effects()

    def research_price(self, player_id, count):
        p = self._player(player_id)
        if not p.get('face_chosen', True):
            # 黑白面未定时不享受任一面的情报折扣。
            return max(0, count) * self.rules['research_cost']
        passive = HEROES[p['hero']].get('passive',{})
        if self.state['round']==1 and passive.get('initial_research_free'):
            return 0
        return max(0,count-passive.get('research_free',0))*self.rules['research_cost']

    def _apply(self,player_id,action):
        kind=action['type'];p=self._player(player_id)
        if kind in ('test_add_card', 'test_grant'):
            self._test_action(p, action)
            return
        if kind=='choose_face':
            from guild_face_select import choose
            choose(self,p,action)
            return
        if kind=='draft_pick':
            from guild_draft import pick
            pick(self,p,action)
            return
        if self.state['phase']=='draft' and kind!='choice':
            raise ValueError('请先完成开局轮抽，再购买情报或进行其他行动。')
        if self.state['phase']=='face' and kind!='choice':
            raise ValueError('请先选择看板娘的白面或黑面。')
        if kind=='mulligan':
            if self.state['round']!=1 or self.state['phase']!='research' or p['researched'] or p['mulligan_done'] or self.state.get('pending'):
                raise ValueError('只能在开局留牌前换牌一次。')
            cards=action.get('cards',[]);self._check_cards(cards,p['offered'])
            if len(cards)>5: raise ValueError('开局最多更换5张手牌。')
            for card in cards: p['offered'].remove(card)
            p['offered']+=self._draw(len(cards));self.state['discard']+=cards;p['mulligan_done']=True
            self._log('%s更换%s张起始手牌。'%(p['name'],len(cards)),p);return
        if kind=='sell_gem':
            if self.state['phase']=='finished' or p['gems']<1: raise ValueError('没有可以售卖的宝石。')
            p['gems']-=1;p['gold']+=3;self.state['gems_supply']+=1
            self._log('%s售卖宝石，金币+3。'%p['name'],p);return
        self._hero__apply(player_id,action)

    def _test_action(self, p, action):
        if not self.rules['options'].get('test_mode', False):
            raise ValueError('房间未开启测试模式。')
        if (self.state['phase'] not in ('research', 'action', 'final')
                or self.state.get('pending') or p.get('withdrawn')):
            raise ValueError('当前阶段无法使用测试工具。')
        if action['type'] == 'test_add_card':
            card_id = action.get('card')
            card = self.cards.get(card_id, {}) if type(card_id) is int else {}
            if not card.get('available', False) or card.get('archived_print'):
                raise ValueError('请选择可用的事件卡。')
            p['hand'].append(card_id)
            self._log('%s通过测试模式加入了一张事件卡。' % p['name'], p)
            return

        key, amount = action.get('resource'), action.get('amount')
        if not isinstance(key, str) or key not in TEST_GRANTS:
            raise ValueError('请选择可获取的资源或标记。')
        if type(amount) is not int or not 1 <= amount <= TEST_GRANT_LIMIT:
            raise ValueError('获取数量须为 1–%s 的整数。' % TEST_GRANT_LIMIT)
        if key.startswith('tag:'):
            p['tags'].extend([key[4:]] * amount)
        else:
            p[key] = p.get(key, 0) + amount
        self._log('%s通过测试模式获得%s ×%s。' % (p['name'], TEST_GRANTS[key], amount), p)

    def _complete_action_frame(self):
        if self.state.get('pending') or self.state.get('effects'):
            return
        frame = self.state.get('action_frame')
        if not frame:
            return
        p = self._player(frame['player'])
        index = frame['index']
        if (p.get('withdrawn') or p.get('timeout_round') == self.state['round']) and not p['passed']:
            self._on_pass(p)
            p.update(passed=True,extra_actions=0)
            self._drain_effects()
            if self.state.get('pending') or self.state.get('effects'):
                return
        self.state['action_frame'] = None
        if not p['passed'] and p['extra_actions']:
            p['extra_actions'] -= 1
            self.state['sequence_origin'] = frame
            self._log('%s执行额外行动。' % p['name'],p)
            return
        if self.state.pop('solo_final_action',False):
            self._finish()
            return
        if self.state.get('season_pre_actions'):
            self.state['season_pre_actions'].pop(0)
            # Declining the preliminary action does not close the normal turn.
            p['passed'] = bool(p.get('withdrawn') or p.get('timeout_round') == self.state['round'])
            if self.state['season_pre_actions']:
                self.state['turn'] = self.state['season_pre_actions'][0]
            elif all(other['passed'] for other in self.state['players']):
                self._season()
            else:
                self._next_turn(self.state['start_player']-1)
            return
        if frame['phase']=='final':
            self.state['final_remaining'][index] = 0 if p['passed'] else max(0,self.state['final_remaining'][index]-1)
            self.state['final_actions_taken'] += 1
            if any(self.state['final_remaining']):
                self._next_turn(index,final=True)
            elif not self.state.get('final_bonus_started'):
                self.state['final_bonus_started'] = True
                for i,other in enumerate(self.state['players']):
                    level = HEROES[other['hero']].get('passive',{}).get('final_extra_level',99)
                    hero_extra = other['hero_level'] >= level
                    if hero_extra:
                        other['gold'] += HEROES[other['hero']].get('passive',{}).get('final_extra_gold',0)
                    bonus_extra = 0
                    for _,c,m in self._active_cards(other):
                        bonus = c.get('final_bonus') or {}
                        if bonus:
                            other['gold'] += bonus.get('gold',0)
                            bonus_extra += int(bonus.get('action',0))
                            self._log('%s的「%s」发动，获得%s金币并再执行一次主要行动。' % (other['name'],c['name'],bonus.get('gold',0)),other)
                    if hero_extra or bonus_extra:
                        other['passed'] = False
                        self.state['final_remaining'][i] = (1 if hero_extra else 0) + bonus_extra
                if any(self.state['final_remaining']):
                    self._next_turn(index,final=True)
                else:
                    self._finish()
            else:
                self._finish()
        elif self.state['miasma'] <= self.state['civ']+1 and not self.rules.get('options',{}).get('solo'):
            self._begin_final(index,'tracks')
        elif all(other['passed'] for other in self.state['players']):
            if self.state['max_rounds'] and self.state['round']>=self.state['max_rounds']:
                self._begin_final(index,'round_limit')
            else:
                self._season()
        else:
            self._next_turn(index)

    def _play(self,p,action,free=False):
        card=self.cards.get(action.get('card'),{})
        passive = HEROES[p['hero']]['passive']
        double = action.get('double', False)
        repeat = passive.get('double_play')
        if type(double) is not bool or (double and (
                not repeat or free or action.get('_source')
                or set(repeat['excluded_tags']).intersection(card.get('tags', []))
                or card.get('point', 0) < repeat['min_point'])):
            raise ValueError('此卡不能使用双倍打出。')
        original_civ = self.state['civ']
        self._full__play(p, action, free)
        milestone = passive.get('played_multiple')
        if milestone and len(p['played']) % milestone['per'] == 0:
            p['pot'] += milestone['pot']
            self._log('%s的角色能力：事件总数达到%s的倍数，秘药+%s。' %
                      (p['name'], milestone['per'], milestone['pot']), p)
        if any(card.get('requirements', {}).values()):
            p['gold'] += passive.get('requirements_gold', 0)
        price = card.get('price', -1)
        bonus = passive.get('price_bonus')
        if bonus and price >= 0 and price % bonus['modulo'] in bonus['remainders']:
            p['gold'] += bonus['gold']
            if 'private_draw' in bonus:
                self._hero_draw(p, bonus['private_draw'])
        for _, active, _ in self._active_cards(p):
            bonus = active.get('price_play_bonus')
            if bonus and price % bonus['modulo'] in bonus['remainders']:
                p['gold'] += bonus['gold']
                break
        bonus = passive.get('printed_tags_bonus')
        if bonus and any(set(card.get('tags', [])) == set(tags) for tags in bonus['tags']):
            p['gold'] += bonus['gold']
        if double:
            self._enqueue(p, [dict(op='repeat_play', card=card['id'], civ=original_civ)],
                          self._source(p, len(p['played']) - 1))

    def _development_payment(self,p,count,action,free=False):
        spend = action.get('festival', {})
        if not isinstance(spend, dict):
            raise ValueError('庆典抵扣参数不正确。')
        options = self.rules['options']
        if spend and not (options['forest'] or options['festival_preparation']):
            raise ValueError('本局没有庆典碎片。')
        selected = action.get('slots', [])
        for key, amount in spend.items():
            if key not in selected or key not in self.DEVELOPMENT_FESTIVAL_CAPS or type(amount) is not int or amount < 0:
                raise ValueError('只能为选中的金币、力量或秘药发展条件使用庆典。')
            if amount > self.DEVELOPMENT_FESTIVAL_CAPS[key]:
                raise ValueError('庆典抵扣超过费用。')
        total = sum(spend.values())
        if total > p['festival_tokens']:
            raise ValueError('庆典碎片不足。')
        if free and total:
            raise ValueError('免费发展无需支付庆典。')
        if type(count) is not int or count<1 or p['affection']+count>5:
            raise ValueError('发展次数超出可解锁的好感度。')
        slots = self.rules['development_slots']
        if not isinstance(selected,list) or len(selected)!=count or any(type(s) is not str for s in selected) or len(set(selected))!=count or any(s not in slots or s in p['developed'] for s in selected):
            raise ValueError('请选择尚未解锁且不重复的发展条件。')
        costs = Counter()
        if not free:
            budget = dict(p)
            if spend:
                self._credit_festival(budget, spend)
            for slot in selected:
                if not self._requirements(budget,slots[slot].get('requirements',{})):
                    raise ValueError('尚未满足发展条件。')
                costs.update(slots[slot].get('costs',{}))
        return spend, costs

    @staticmethod
    def _credit_festival(p, spend):
        p['festival_tokens'] -= sum(spend.values())
        for key, amount in spend.items():
            p[key] += amount * (5 if key == 'gold' else 1)

    def _develop(self,p,count,action,free=False):
        spend, costs = self._development_payment(p,count,action,free)
        if spend:
            self._credit_festival(p, spend)
        self._pay(p,costs)
        p['hand'].extend(self._draw(count))
        hero = HEROES[p['hero']]
        for slot in action['slots']:
            p['developed'].append(slot)
            p['affection'] += 1
            p['available'] += 1
            p['strength'] += hero.get('passive',{}).get('on_affection_strength',0)
            self._emit(p,'affection')
            level = {2:2,5:3}.get(p['affection'])
            if level:
                p['hero_level'] = level
                upgrade = deepcopy(hero.get('upgrade%s'%level,{}))
                special = []
                if 'claim_hidden_star' in upgrade or upgrade.get('claim_hidden_tile'):
                    special.append(dict(op='claim_replace',concealed=True,reduce_miasma=True))
                if 'claim_achievement_discount' in upgrade:
                    special.append(dict(op='achievement',discount=upgrade['claim_achievement_discount']))
                self._enqueue(p,[dict(op='effect',effect=upgrade)]+special,dict(player=p['id'],hero=p['hero']))
                self._emit(p,'upgrade',dict(level=level))

    def _potion(self,p,action):
        error = use_error(self,p,action)
        if error:
            raise ValueError(error)
        option = action.get('option')
        potion = POTIONS[option]
        self._pay(p,{'pot':potion['cost']})
        if not action.get('_preserve_slot') and option not in self.state['potions_used']:
            self.state['potions_used'].append(option)
        if option=='free_card':
            self._enqueue(p,[dict(op='play',free=True)],action.get('_source'))
        elif option=='build':
            # 秘药据点化必须完成一次建设：前置检查已保证至少有一个付得起的目标，
            # 不再允许略过（旧版可选略过会被白扣秘药）。
            self._enqueue(p,[dict(op='build',free=True,optional=False)],action.get('_source'))
        else:
            self._effects(p,potion.get('effect',{}),action)

    def _achievement(self,p,action,discount=0):
        card=ACHIEVEMENTS.get(action.get('id'),{})
        if not card.get('solo'):return self._full__achievement(p,action,discount)
        for costs in self._achievement_payment(p,dict(action,public=True),discount):
            self._pay(p,costs)
        self.state['public_achievements'].remove(action['id']);p['earned_achievements'].append(action['id'])
        self._effects(p,card['effect']);self._emit(p,'achievement')
        self._log('%s完成单人王权《%s》。'%(p['name'],card['name']),p)

    def _take_loot(self,p,loot_id,action=None):
        before=(self.state['civ'],self.state['miasma'])
        self._full__take_loot(p,loot_id,action)
        self._collect_flags(p,before)

    def _bases(self,p):
        return self._core__bases(p)+int(bool(p.get('lab')))

    def build_cost(self,player_id,tile_id):
        cost=self._full_build_cost(player_id,tile_id)
        p=self._player(player_id)
        surcharge=max(0,cost-self.rules['build_cost'])
        reduction=sum(c.get('build_surcharge_discount',0) for _,c,_ in self._active_cards(p))
        return self.rules['build_cost']-p.get('_build_discount',0)+max(0,surcharge-reduction)

    def _build(self,p,tile_id,free=False,no_surcharge=False):
        self._full__build(p,tile_id,free,no_surcharge)
        if self.rules['options']['forest']:
            self._enqueue(p,[dict(op='clear_forest',tile=tile_id)])

    @staticmethod
    def _hex_distance(a,b):
        q,r = a['q']-b['q'],a['r']-b['r']
        return max(abs(q),abs(r),abs(q+r))

    def _adjacent_labs(self,cell):
        return [p for p in self.state['players'] if p.get('lab') and self._hex_distance(cell,p['lab'])==1]

    def _remote_discount(self,cell):
        if any(n['owner'] is not None for n in self._neighbors(cell)):
            return None
        for other in self.state['players']:
            for _,card,_ in self._active_cards(other):
                passive = card.get('global_passive',{})
                if passive.get('remote_region') == self._region(cell):
                    return passive.get('remote_discount',0)
        return None

    def can_explore(self,player_id,tile_id,allow_hole=False):
        p=self._player(player_id)
        if p['hero_level'] < HEROES[p['hero']]['passive'].get('explore_min_level', 0):return False
        return self._full_can_explore(player_id,tile_id,allow_hole=allow_hole)

    def _exploration_cost(self,p,cell,stars,was_revealed,discount=0,flash=False,explain=False):
        neighbors = sum(self._visible_stars(n) for n in self._neighbors(cell) if n['owner'] is None)
        value = 5*((0 if flash and not cell.get('boss') else stars)+neighbors)
        star_discounts=[]
        for passive in self._passives(p):
            if was_revealed:
                discount += passive.get('explore_revealed_discount',0)
            threshold = passive.get('explore_stars_discount',{})
            if stars >= threshold.get('min',10**9):
                discount += threshold.get('discount',0)
                star_discounts.append(dict(min=threshold['min'],amount=threshold.get('discount',0)))
            region = passive.get('explore_region_discount',{})
            if region.get('region')==self._region(cell):
                discount += region.get('discount',0)
            if was_revealed and TILES[cell['loot']].get('point',0)>0:
                discount += passive.get('explore_point_discount',0)
            if any(n['base'] and n['owner']==p['id'] for n in self._neighbors(cell)) or any(x['id']==p['id'] for x in self._adjacent_labs(cell)):
                discount += passive.get('explore_adjacent_base_discount',0)
        discount += self._remote_discount(cell) or 0
        total=max(10,value-discount)
        if explain:
            return dict(raw_gold=value,discount=discount,gold=total,minimum_adjustment=max(0,10-(value-discount)),
                        target_stars=stars,star_discounts=star_discounts)
        return total

    def explore_preview(self,player_id,tile_id,strength=0):
        p,cell = self._player(player_id),self._cell(tile_id)
        if type(strength) is not int or not 0<=strength<=p['strength']:
            raise ValueError('力量数量无效。')
        stars = self._visible_stars(cell)
        known = cell['revealed']
        possible = [t.get('star',0) for t in TILES.values()]
        cost = lambda n:max(0,self._exploration_cost(p,cell,n,known)-5*strength)
        return dict(eligible=self.can_explore(player_id,tile_id),cost=cost(stars),min_cost=cost(stars if known else min(possible)),
                    max_cost=cost(stars if known else max(possible)),uncertain=not known,stars=stars,
                    neighbor_stars=sum(self._visible_stars(n) for n in self._neighbors(cell) if n['owner'] is None),strength=strength)

    def _prepare_explore(self,p,task):
        cell=self._cell(task['step']['tile'])
        if self._has_passive(p, 'swap_before_explore') and not cell['revealed'] and not task['step'].get('chris_checked'):
            task=deepcopy(task);task['step']['chris_checked']=True
            self._enqueue(p,[dict(op='chris_explore_swap',payment=task)])
            return False
        result=self._full__prepare_explore(p,task)
        if not result and TILES[cell['loot']].get('ishole'):
            if task['step'].get('retry_hole'):
                p['extra_actions']=max(0,p['extra_actions']-int(task['step'].get('hole_extra',True)))
                retry = {k:v for k,v in task['step'].items() if k not in ('tile','op','chris_checked')}
                self._enqueue(p,[dict(retry,op='explore',optional=True,retry_hole=True)])
        return result

    def _explore(self,p,action):
        before=(self.state['civ'],self.state['miasma'])
        result=self._hero__explore(p,action)
        self._collect_flags(p,before)
        if result=='explored':
            self._dragon_toward(p,action['tile'])
            cell=self._cell(action['tile']);dragon=self.state.get('dragon',{})
            if cell.get('boss') and dragon.get('active') and dragon.get('eggs'):
                dragon['eggs']=0
                self._log('魔王板块被控制，潜行之龙的龙蛋标记全部移除。',p)
        return result

    def _points(self,p,item):
        points = item.get('point',0)
        for rule in item.get('scoring',[]):
            stat = rule['stat']
            if stat.endswith(':self'):
                meta = item.get('_meta',{})
                key = {'attached:self':'adventurers','attached_tiles:self':'tiles','counters:self':'counters'}[stat]
                value = len(meta.get(key,[])) if key=='tiles' else meta.get(key,0)
            else:
                value = self._stat(p,stat)
            if 'threshold' in rule:
                score = rule.get('point',1) if value>=rule['threshold'] else 0
            else:
                score = value//max(1,rule.get('per',1))*rule.get('point',1)
            points += min(score,rule.get('max',10**9))
        return points + sum(self._tags(p)[tag]*value for tag,value in item.get('point_per_tag',{}).items())

    def score_breakdown(self,player_id):
        d=self._hero_score_breakdown(player_id);p=self._player(player_id)
        d.update(gems=p.get('gems',0)*2,festival=p.get('festival_tokens',0),
                 monsters=p.get('monster_tokens',0)*p['hero_level'],dragon=p.get('dragon_points',0))
        contribution=p.get('contribution',0)
        d['contribution']=0 if contribution<2 else 1 if contribution<4 else 2 if contribution<6 else 4 if contribution<8 else 6 if contribution<9 else 8
        return d

    def view(self,player_id=None,reveal=False):
        view=self._hero_view(player_id,reveal)
        from guild_draft import redact
        redact(view,player_id)
        from guild_face_select import redact as redact_face
        redact_face(view,player_id,reveal)
        view.pop('variable_supply',None)
        view.pop('quest_deck',None)
        for p in view['players']:
            if p['id']!=player_id and not reveal:
                p.pop('quest_offered',None);p.pop('prologue_offered',None)
        view['variable_remaining']=len(self.state.get('variable_supply',[]))
        for c in view['board']:
            c['point']=c['region']
            original=self._cell(c['id'])
            c['visible_star']=self._visible_stars(original)
            if not c['revealed']:
                c['image']=17 if c.get('boss') else 1083 if c.get('back_star')==2 else 2
                c['back_source']=('images/piece_png/17.png' if c.get('back_star')==3 else asset(87 if c.get('back_star')==2 else 88)) if c.get('boss') else asset(83) if c.get('back_star')==2 else 'images/piece_png/2.png'
        view['options']=deepcopy(self.rules['options'])
        if player_id is not None and view['options'].get('test_mode'):
            view['test_grants'] = {
                'maximum': TEST_GRANT_LIMIT,
                'items': [{'key': key, 'label': label} for key, label in TEST_GRANTS.items()],
            }
        return view

    def _resolution_init(self):
        self.state.update(effects=[], pending=None, choice_serial=0, instance_serial=0,
                          action_frame=None, final_bonus_started=False)
        for p in self.state['players']:
            p.update(card_states=[], extra_actions=0, first_action_round=0,
                     lab=None, lab_ready=False, private_tiles={}, gold_payment_strength=0)
            for key in ('wisdom', 'flash'):
                p[key] = HEROES[p['hero']].get(key, 0)

    def _card_states(self, p):
        # Older in-memory snapshots and developer fixtures have no metadata.
        states = p.setdefault('card_states', [])
        while len(states) < len(p['played']):
            self.state['instance_serial'] = self.state.get('instance_serial', 0) + 1
            states.append(dict(uid=self.state['instance_serial'], face_down=False,
                               adventurers=0, tiles=[], counters=0))
        return states

    def _source(self, p, index):
        return dict(player=p['id'], uid=self._card_states(p)[index]['uid'])

    def _source_card(self, source):
        if not source or 'uid' not in source:
            return None
        for p in self.state['players']:
            for i, meta in enumerate(self._card_states(p)):
                if meta['uid'] == source['uid']:
                    return p, i, self.cards[p['played'][i]], meta
        return None

    def _active_cards(self, p):
        return [(i, self.cards[c], meta) for i, (c, meta) in
                enumerate(zip(p['played'], self._card_states(p))) if not meta['face_down']]

    def _passives(self, p):
        return [HEROES[p['hero']].get('passive', {})] + [c.get('passive', {}) for _, c, _ in self._active_cards(p)]

    def _has_passive(self, p, name):
        return any(x.get(name) for x in self._passives(p))

    def _stat(self,p,stat):
        if stat=='permanent_cards':return sum(bool(c.get('passive') or c.get('triggers') or c.get('global_passive') or c.get('build_surcharge_discount') or c.get('price_play_bonus')) for _,c,_ in self._active_cards(p))
        count=self._full__stat(p,stat)
        if stat in ('tiles','pieces'):count+=len(p.get('hero_tiles',[]))
        if stat=='holes':count+=sum(TILES[t].get('ishole',False) for t in p.get('hero_tiles',[]))
        return count

    def _conditional_tags(self, p, c):
        rule = c.get('conditional_tags', {})
        return rule.get('tags', []) if rule and self._condition(p, rule['condition']) else []

    def _tags(self,p):
        tags=self._full__tags(p)
        for tile in p.get('hero_tiles',[]):tags.update(TILES[tile].get('tags',[]))
        return tags

    def _condition(self, p, cond, context=None):
        context = context or {}
        if 'not' in cond and self._condition(p, cond['not'], context):
            return False
        if 'any' in cond and not any(self._condition(p, c, context) for c in cond['any']):
            return False
        if 'stat' in cond:
            value = self._stat(p, cond['stat'])
            if value < cond.get('min', cond.get('value', 0)) or value > cond.get('max', float('inf')):
                return False
        if 'round' in cond and self.state['round'] != cond['round']:
            return False
        if 'discounted' in cond and bool(context.get('discounted')) != cond['discounted']:
            return False
        return True

    def _requirements(self, p, req, tag_discount=False):
        if not self._core__requirements(p, req, tag_discount):
            return False
        return all(self._stat(p, k) >= req[k] for k in
                   ('holes', 'untagged', 'earned_achievements', 'wisdom', 'flash') if k in req)

    def _pay(self,p,costs,preview=False):
        costs=dict(costs)
        if self._has_passive(p, 'tile_potion_payment') and costs.get('pot',0)>p['pot']:
            needed=costs['pot']-p['pot']
            if len(p['tiles'])>=needed:
                tiles=p['tiles'][:needed];del p['tiles'][:needed];costs['pot']-=needed
                if not preview:
                    for tile in tiles:
                        self._emit(p,'consume_tile',dict(tile=tile))
        return self._full__pay(p,costs,preview=preview)

    def _affordable(self,p,costs):
        if self._has_passive(p, 'tile_potion_payment') and costs.get('pot',0)>p['pot']:
            costs=dict(costs,pot=max(0,costs['pot']-len(p['tiles'])))
        return self._full__affordable(p,costs)

    @contextmanager
    def _track_card_gold(self, p, active=True):
        previous = getattr(self, '_card_gold_watch', None)
        if not active or (previous is not None and previous['player'] is p):
            yield
            return
        watch = dict(player=p, balance=p['gold'])
        self._card_gold_watch = watch
        try:
            yield
        finally:
            self._card_gold_watch = previous
        # Compare against the balance after payments so a card can give gold
        # even if playing it cost more than the amount it awarded.
        if p['gold'] > watch['balance']:
            self.state['card_coin_serial'] = self.state.get('card_coin_serial', 0) + 1
            p['card_coin_serial'] = p.get('card_coin_serial', 0) + 1

    def _enqueue(self, p, steps, source=None, context=None, front=False):
        if getattr(self, '_card_gold_watch', None) is not None:
            context = dict(context or {}, card_play=True)
        tasks = [dict(player=p['id'], step=deepcopy(step), source=deepcopy(source),
                      context=deepcopy(context or {})) for step in steps]
        queue = self.state.setdefault('effects', [])
        if front:
            queue[:0] = tasks
        else:
            queue.extend(tasks)

    def _emit(self,p,event,context=None):
        self._full__emit(p,event,context)
        if event=='reveal' and (context or {}).get('hole'):
            for other in self.state['players']:
                gold = HEROES[other['hero']]['passive'].get('hole_reveal_gold', 0)
                if gold:
                    other['gold'] += gold
                    self._log('%s的角色能力：公开洞穴，金币+%s。' % (other['name'], gold), other)

    def _gain_tags(self,p,tags,store=True,origin=None):
        self._full__gain_tags(p,tags,store,origin)
        passive = HEROES[p['hero']]['passive']
        p['gold'] += len(tags) * passive.get('gold_per_tag', 0)
        if 'private_draw_tag' in passive:
            self._hero_draw(p, tags.count(passive['private_draw_tag']) * passive['private_draw_per_tag'])

    def _effects(self,p,effects,action=None):
        before=(self.state['civ'],self.state['miasma'])
        self._hero__effects(p,effects,action)
        self._collect_flags(p,before)

    def _prompt(self, task, title, options, minimum=1, maximum=1, optional=False, mode='select'):
        if len(options) < minimum and mode == 'select':
            self._effects(self._player(task['player']), task['step'].get('otherwise', {}),
                          dict(_source=task['source'], _context=task['context']))
            return
        self.state['choice_serial'] = self.state.get('choice_serial', 0) + 1
        self.state['pending'] = dict(id=self.state['choice_serial'], player=task['player'],
            title=title, options=options, min=minimum, max=min(maximum, len(options)) if mode == 'select' else maximum,
            optional=optional, mode=mode, task=task)

    def _resolve_choice(self, p, action):
        pending = self.state.get('pending')
        if not pending or pending['player'] != p['id'] or action.get('choice_id') != pending['id']:
            raise ValueError('此选择已更新，或不属于你的公会。')
        selected = action.get('selected', [])
        if not isinstance(selected, list) or any(type(i) is not int for i in selected) or len(set(selected)) != len(selected):
            raise ValueError('请选择有效且不重复的项目。')
        if any(i < 0 or i >= len(pending['options']) for i in selected):
            raise ValueError('所选项目不在当前选项中。')
        skipping = action.get('skip') is True
        if skipping and not pending['optional']:
            raise ValueError('当前效果必须完成选择。')
        if not skipping and pending['mode'] in ('select', 'payment') and not pending['min'] <= len(selected) <= pending['max']:
            raise ValueError('选择数量不符合当前效果。')
        self.state['pending'] = None
        old_queue = self.state['effects']
        self.state['effects'] = []
        task = pending['task']
        context = task['context']
        with self._track_card_gold(p, context.get('card_play') or context.get('on_play')):
            if skipping:
                self._effects(p, task['step'].get('otherwise', {}), dict(_source=task['source'], _context=context))
            else:
                values = [deepcopy(pending['options'][i]['value']) for i in selected]
                self._complete_step(p, task, values, action.get('action', {}))
        self.state['effects'].extend(old_queue)
        self._drain_effects()

    def _drain_effects(self):
        while self.state.get('effects') and not self.state.get('pending'):
            task = self.state['effects'].pop(0)
            remaining = self.state['effects']
            self.state['effects'] = []
            self._run_step(self._player(task['player']), task)
            self.state['effects'].extend(remaining)

    def _card_option(self, card_id, value=None):
        card = self.cards[card_id]
        # `card` 让客户端用目录内的扫描卡面渲染（image_path 指向的 TTS 图未必随包附带）。
        return dict(value=card_id if value is None else value, card=card_id, label=card['name'], image=card['image_path'])

    def _tile_options(self, p):
        return [dict(value=i, label=TILES[t]['name'], image=TILES[t].get('source','images/piece_png/%s.png' % TILES[t]['image'])) for i,t in enumerate(p['tiles'])]

    @staticmethod
    def _board_option(c):
        return dict(value=c['id'], label='选择此处', board=True, q=c['q'], r=c['r'])

    def _flip(self,source):
        found=self._source_card(source)
        if found and found[0].get('special_attached')==found[3]['uid']:
            found[0]['special_attached']=None;found[0]['special_adventurer']=True
        return self._full__flip(source)

    def _supply(self, p, step, action):
        if step.get('variable'):
            if not self.state.get('variable_supply'):
                self._log('变动板块供应已用完，跳过领取。',p)
                return
            loot = self._draw_variable(placed=False)
        else:
            loot = step.get('tile', 'tile21')
        self._take_loot(p, loot, dict(action, no_miasma=True))

    def _run_step(self, p, task):
        before=self._card_effect_counts(p)
        context = task['context']
        with self._track_card_gold(p, context.get('card_play') or context.get('on_play')):
            self._execute_step(p,task)
        self._log_card_effect_counts(p,task,before)

    @staticmethod
    def _card_filter(card, rule):
        tags = card.get('tags', [])
        if card.get('price',0)>rule.get('price_max',10**9):return False
        if rule.get('extra_cost') and not (card.get('costs') or card.get('consume_piece')):return False
        if rule.get('has_point') and not (card.get('point') or card.get('scoring')):
            return False
        if rule.get('tag') and rule['tag'] not in tags:
            return False
        if rule.get('any_tag') and not any(t in tags for t in rule['any_tag']):
            return False
        return True

    @staticmethod
    def _region(c):
        return c.get('region',min(3,4-max(abs(c['q']),abs(c['r']),abs(c['q']+c['r']))))

    def _nested_discount(self,p,step):
        return step.get('discount',0)+sum(self._stat(p,s) for s in step.get('discount_stats',[]))

    def _can_nested_play(self,p,c,step):
        card = self.cards[c]
        if not card.get('available',False):
            return False
        consume = 0 if step.get('ignore_extra') else card.get('consume_piece',0)
        if len(p['tiles'])+(p['pot'] if self._has_passive(p,'tile_potion_payment') else 0) < consume:
            return False
        costs = Counter(step.get('costs',{}))
        if not step.get('ignore_extra'):
            costs.update(card.get('costs',{}))
        price = 0 if step.get('free') else max(0,card['price']-self._nested_discount(p,step))
        if card.get('can_trans'):
            price = max(0,price-5*max(0,p['strength']-costs.get('strength',0)))
        costs['gold'] += price
        if self._has_passive(p,'tile_potion_payment'):
            # Check the two interchangeable resources as one payment pool.
            costs=dict(costs)
            if consume+costs.pop('pot',0)>len(p['tiles'])+p['pot']:return False
        return self._affordable(p,costs)

    def _complete_step(self, p, task, values, extra):
        before = self._card_effect_counts(p)
        self._execute_choice_step(p,task,values,extra)
        self._log_card_effect_counts(p,task,before)

    def _card_effect_counts(self,p):
        return {'持有迷宫板块':len(p['tiles']),'手牌':len(p['hand']),
                '好感度':p['affection'],'可用冒险者':p['available'],
                '声望奖励':p.get('reputation',0),
                '据点':sum(c['owner']==p['id'] and c['base'] for c in self.state['board']),
                '公开迷宫':sum(bool(c['revealed']) for c in self.state['board'])}

    def _log_card_effect_counts(self,p,task,before):
        found=self._source_card(task.get('source'))
        if not found:
            return
        after=self._card_effect_counts(p)
        changes=['%s%+d' % (key,after[key]-before[key]) for key in before if before[key]!=after[key]]
        if changes:
            self._log('%s的《%s》效果：%s。' % (p['name'],found[2]['name'],'、'.join(changes)),p)

    def _resolution_view(self, view, player_id, reveal=False):
        view['treasure_rewards'] = {key:dict(data,description=self._treasure_reward(key)) for key,data in self.rules['treasures'].items()}
        view.pop('effects',None)
        view.pop('action_frame',None)
        pending = self.state.get('pending')
        if pending:
            own = pending['player'] == player_id
            view['pending'] = {k:deepcopy(pending[k]) for k in ('id','player')}
            if own:
                view['pending'].update({k:deepcopy(pending[k]) for k in ('title','options','min','max','optional','mode')})
                if pending['mode']=='payment':
                    p = self._player(player_id)
                    step = pending['task']['step']
                    card = self.cards.get(step.get('card'),{})
                    view['pending']['payment'] = dict(
                        strength_max=p['strength'] if step['op']=='explore_payment' else
                            min(max(0,p['strength']-card.get('costs',{}).get('strength',0)),
                                (max(0,card.get('price',0)-self._nested_discount(p,step))+4)//5)
                            if not step.get('free') and (card.get('can_trans') or self._has_passive(p,'strength_as_gold')) else 0,
                        pot_max=p['pot'] if step.get('potion_strength') else 0,
                        flash=bool(step['op']=='explore_payment' and p.get('flash') and self._has_passive(p,'flash_explore')),
                        lab=bool(step['op']=='explore_payment' and p.get('lab_ready')),
                        target=step.get('tile'),card=step.get('card'),discount=self._nested_discount(p,step),
                        free=step.get('free',False),ignore_extra=step.get('ignore_extra',False))
                    if step['op'] == 'explore_payment':
                        cell = self._cell(step['tile'])
                        context = pending['task']['context']
                        cost = lambda flash: self._exploration_cost(p,cell,TILES[cell['loot']].get('star',0),
                            context.get('was_revealed',cell['revealed']),step.get('discount',0),flash)
                        view['pending']['payment'].update(gold_base=cost(False), gold_flash=cost(True),
                            strength_max=min(p['strength'],(cost(False)+4)//5),
                            pot_max=min(p['pot'],(cost(False)+5*step['potion_strength']-1)//(5*step['potion_strength'])) if step.get('potion_strength') else 0,
                            cost_details=self._exploration_cost(p,cell,TILES[cell['loot']].get('star',0),
                                context.get('was_revealed',cell['revealed']),step.get('discount',0),explain=True),
                            flash_cost_details=self._exploration_cost(p,cell,TILES[cell['loot']].get('star',0),
                                context.get('was_revealed',cell['revealed']),step.get('discount',0),True,explain=True),
                            target_name=TILES[cell['loot']]['name'], target_image=TILES[cell['loot']]['source'],
                            potion_strength=step.get('potion_strength',0),
                            tiles_as_strength=self._has_passive(p,'tiles_as_strength'))
            else:
                view['pending']['title'] = '等待对方完成卡牌效果'
                if pending['task']['step']['op']=='explore_payment':
                    view['pending'].update(title='等待对方支付探索资源',target=pending['task']['step']['tile'])
        for player in view['players']:
            own = player['id']==player_id
            if not own and not reveal:
                player.pop('private_tiles',None)
        return view

    def _treasure_reward(self, key):
        data = self.rules['treasures'][key]
        parts = ['声望 +%s' % data.get('point',0)]
        parts += ['%s +%s' % (LABELS[k],data[k]) for k in RESOURCES if data.get(k)]
        if data.get('tags'):
            parts.append('三种标记各 +1')
        return ' / '.join(parts)

    def _full__feedback(self, kind, message, p):
        serial = self.state.get('feedback', {}).get('id', 0) + 1
        self.state['feedback'] = dict(id=serial, kind=kind, message=message, player=p['id'])

    def _full__sell(self, p, action):
        pending = self.state.get('pending')
        if action['type'] == 'sell_event':
            card = action.get('card')
            if type(card) is not int or card not in p['hand']:
                raise ValueError('只能售卖自己手中的事件卡。')
            task = pending['task'] if pending and pending['player'] == p['id'] else {}
            step = task.get('step', {})
            if step.get('op') == 'play_payment' and step.get('card') == card and p['hand'].count(card) == 1:
                raise ValueError('这张卡已进入出牌结算，不能同时售卖；可以卖其他手牌。')
            p['hand'].remove(card)
            if not self.cards[card].get('special'):self.state['discard'].append(card)
            p['gold'] += 1
            message = '%s售卖一张事件卡，获得1金币（不消耗行动）。' % p['name']
            self._log(message, p)
        else:
            self._core__apply(p['id'], action)
            message = '%s售卖一张王权卡，获得%s金币（不消耗行动）。' % (p['name'],self.rules['discard_achievement_gold'])
        self._feedback('coin', message, p)
        # Hand-index prompts must be regenerated after a sale. Never replay
        # reveal/payment steps: that could change the hidden-board context.
        if pending and pending['player'] == p['id'] and pending['task']['step']['op'] in (
                'discard_draw', 'discard_gain', 'play_facedown', 'play', 'achievement'):
            self.state['pending'] = None
            self.state['effects'].insert(0, pending['task'])
            self._drain_effects()
            self._complete_action_frame()

    def _full___init__(self, *args, **kwargs):
        self._core___init__(*args, **kwargs)
        self._resolution_init()
        for p in self.state['players']:
            if p.get('face_chosen', True):
                self._apply_hero_initials(p)
        self._drain_effects()

    def _full__apply_hero_initials(self, p):
        """角色专属的开局解锁与开场效果；选面之后才执行。"""
        hero = HEROES[p['hero']]
        # Initial unlocks use normal affection rewards after the effect
        # queue is ready. Their bonus cards never enter the setup draft.
        if hero.get('initial_development'):
            self._develop(p,1,dict(slots=[hero['initial_development']]),free=True)
        if hero.get('initial_special'):
            cards = [c for c,d in self.cards.items() if d['name']==hero['initial_special'] and d.get('special')]
            if not cards:
                raise ValueError('缺少角色专属事件卡。')
            p['hand'].append(cards[0])
        self._enqueue(p,hero.get('initial_steps',[]),dict(player=p['id'],hero=p['hero']))

    def _full__begin_action_phase(self):
        self.state.update(phase='action',turn=self.state['start_player'])
        if not self.rules['options'].get('solo'):
            order = [(self.state['start_player']+i)%len(self.state['players']) for i in range(len(self.state['players']))]
            pre = [i for i in order if self._has_passive(self.state['players'][i],'season_pre_action')
                   and not self.state['players'][i].get('withdrawn')
                   and self.state['players'][i].get('timeout_round') != self.state['round']]
            if pre:
                self.state['season_pre_actions'] = pre
                self.state['turn'] = pre[0]

    def _full_research_price(self, player_id, count):
        p = self._player(player_id)
        if not p.get('face_chosen', True):
            # 黑白面未定时不享受任一面的情报折扣。
            return max(0, count) * self.rules['research_cost']
        passive = HEROES[p['hero']].get('passive',{})
        if self.state['round']==1 and passive.get('initial_research_free'):
            return 0
        return max(0,count-passive.get('research_free',0))*self.rules['research_cost']

    def _full__apply(self, player_id, action):
        p = self._player(player_id)
        kind = action['type']
        if any(str(k).startswith('_') for k in action):
            raise ValueError('不能提交内部规则参数。')
        if self.state['phase']=='finished':
            raise ValueError('对局已经结束。')
        if kind in ('sell_event', 'discard_achievement'):
            self._sell(p, action)
            return
        if kind=='payment_preference':
            amount = action.get('strength',0)
            if not self._has_passive(p,'strength_as_gold') or type(amount) is not int or not 0<=amount<=p['strength']:
                raise ValueError('力量折抵数量无效。')
            if self.state.get('pending') and self.state['pending']['player']!=player_id:
                raise ValueError('请等待当前效果结算。')
            p['gold_payment_strength'] = amount
            return
        if kind=='choice':
            self._resolve_choice(p,action)
            self._complete_action_frame()
            return
        if kind == 'exchange':
            amount=action.get('amount',1)
            if type(amount) is not int or amount<1 or amount>p['pot']:
                raise ValueError('没有足够的实际秘药可供售卖。')
            # Selling potions is a free operation, including exploration payment.
            self._core__apply(player_id,action)
            return
        if self.state.get('pending'):
            raise ValueError('请先完成当前卡牌效果。')
        if kind == 'exchange':
            self._core__apply(player_id,action)
            return
        if kind=='research':
            if self.state['phase']!='research' or p['researched']:
                raise ValueError('现在不能进行情报收集。')
            cards = action.get('cards',[])
            self._check_cards(cards,p['offered'])
            passive = HEROES[p['hero']].get('passive',{}) if p.get('face_chosen', True) else {}
            if self.state['round']==1 and len(cards)>passive.get('initial_research_limit',12 if self.rules['options'].get('solo_difficulty')=='super' else 8):
                raise ValueError('超过该角色开局可保留的情报数量。')
            self._pay(p,{'gold':self.research_price(player_id,len(cards))})
            p['hand'].extend(cards)
            self.state['discard'].extend((Counter(p['offered'])-Counter(cards)).elements())
            p.update(offered=[],researched=True)
            self._log('%s保留%s张情报卡。' % (p['name'],len(cards)),p)
            if all(x['researched'] for x in self.state['players']):
                if any(not p.get('face_chosen', True) and not p.get('withdrawn')
                       for p in self.state['players']):
                    self.state.update(phase='face', face_pending=True)
                    self._log('情报收集完成：请选择看板娘的白面或黑面。')
                else:
                    self._begin_action_phase()
            return
        phase = self.state['phase']
        index = self.state['turn']
        if phase not in ('action','final') or self.state['players'][index]['id'] != player_id or p['passed']:
            raise ValueError('现在不是你的行动回合。')
        self.state['action_frame'] = self.state.pop('sequence_origin', None) or dict(player=player_id,index=index,phase=phase)
        outcome = 'ok'
        if kind=='play':
            self._play(p,action)
        elif kind=='explore':
            # All explorations use the same payment choice, including those
            # granted by cards. The target is public; its face is not leaked.
            cell = self._cell(action.get('tile'))
            if not self.can_explore(player_id,cell['id']):
                raise ValueError('不能探索这个位置。')
            self._enqueue(p,[dict(op='explore_payment',tile=cell['id'],
                                  discount=action.get('_discount',0)+p.pop('next_explore_discount',0))])
        elif kind=='build':
            self._build(p,action.get('tile'))
        elif kind=='develop':
            self._develop(p,action.get('count',len(action.get('slots',[]))),action)
        elif kind=='potion':
            self._potion(p,action)
        elif kind=='ability':
            hero = HEROES[p['hero']]
            ability = hero.get('ability',{})
            if not ability or 'ability' in p['used'] or p['hero_level']>ability.get('max_level',3):
                raise ValueError('看板娘能力当前不可用。')
            self._effects(p,ability,dict(action,_source=dict(player=p['id'],hero=p['hero'])))
            p['used'].append('ability')
        elif kind=='card_action':
            card_id = action.get('card')
            copies = [(i,c,m) for i,c,m in self._active_cards(p) if c['id']==card_id and c.get('available',False) and c.get('action') and m.get('used_round')!=self.state['round']]
            if not copies:
                raise ValueError('没有可用的卡牌特别行动。')
            i, card, meta = copies[0]
            effect = card['action']
            if not self._requirements(p,effect.get('requirements',{})) or len(self.state['players'])<effect.get('min_players',1):
                raise ValueError('尚未满足该特别行动的条件。')
            self._effects(p,effect,dict(action,_source=self._source(p,i),_context=dict(origin='card')))
            meta['used_round'] = self.state['round']
            p['used'].append('card:%s'%card_id)
        elif kind=='achievement':
            self._achievement(p,action)
        elif kind=='pass':
            if not self.state.get('season_pre_actions'):
                self._on_pass(p)
            p.update(passed=True,extra_actions=0)
        else:
            self._variant_action(p,action)
        if p['first_action_round'] != self.state['round'] and phase=='action':
            p['first_action_round'] = self.state['round']
            if kind!='pass' and self._has_passive(p,'season_first_extra'):
                p['extra_actions'] += 1
        self.state['action_count'] += 1
        self.state['last_action'] = dict(player=player_id,type=kind,outcome=outcome)
        names = dict(play='打出事件卡',explore='开始探索',build='建设据点',develop='发展公会',potion='使用秘药',ability='使用看板娘能力',card_action='使用特别行动',achievement='完成王权',hire='雇用冒险者',scout='派遣侦查队',monster_hunt='讨伐魔兽',dragon_hunt='讨伐潜行之龙',forest_purify='净化洞穴')
        if kind != 'play':
            self._log('%s：%s。' % (p['name'],names.get(kind,'休店')),p)
        self._drain_effects()
        self._complete_action_frame()

    def _full__complete_action_frame(self):
        if self.state.get('pending') or self.state.get('effects'):
            return
        frame = self.state.get('action_frame')
        if not frame:
            return
        p = self._player(frame['player'])
        index = frame['index']
        if (p.get('withdrawn') or p.get('timeout_round') == self.state['round']) and not p['passed']:
            self._on_pass(p)
            p.update(passed=True,extra_actions=0)
            self._drain_effects()
            if self.state.get('pending') or self.state.get('effects'):
                return
        self.state['action_frame'] = None
        if not p['passed'] and p['extra_actions']:
            p['extra_actions'] -= 1
            self.state['sequence_origin'] = frame
            self._log('%s执行额外行动。' % p['name'],p)
            return
        if self.state.pop('solo_final_action',False):
            self._finish()
            return
        if self.state.get('season_pre_actions'):
            self.state['season_pre_actions'].pop(0)
            # Declining the preliminary action does not close the normal turn.
            p['passed'] = bool(p.get('withdrawn') or p.get('timeout_round') == self.state['round'])
            if self.state['season_pre_actions']:
                self.state['turn'] = self.state['season_pre_actions'][0]
            elif all(other['passed'] for other in self.state['players']):
                self._season()
            else:
                self._next_turn(self.state['start_player']-1)
            return
        if frame['phase']=='final':
            self.state['final_remaining'][index] = 0 if p['passed'] else max(0,self.state['final_remaining'][index]-1)
            self.state['final_actions_taken'] += 1
            if any(self.state['final_remaining']):
                self._next_turn(index,final=True)
            elif not self.state.get('final_bonus_started'):
                self.state['final_bonus_started'] = True
                for i,other in enumerate(self.state['players']):
                    level = HEROES[other['hero']].get('passive',{}).get('final_extra_level',99)
                    hero_extra = other['hero_level'] >= level
                    if hero_extra:
                        other['gold'] += HEROES[other['hero']].get('passive',{}).get('final_extra_gold',0)
                    bonus_extra = 0
                    for _,c,m in self._active_cards(other):
                        bonus = c.get('final_bonus') or {}
                        if bonus:
                            other['gold'] += bonus.get('gold',0)
                            bonus_extra += int(bonus.get('action',0))
                            self._log('%s的「%s」发动，获得%s金币并再执行一次主要行动。' % (other['name'],c['name'],bonus.get('gold',0)),other)
                    if hero_extra or bonus_extra:
                        other['passed'] = False
                        self.state['final_remaining'][i] = (1 if hero_extra else 0) + bonus_extra
                if any(self.state['final_remaining']):
                    self._next_turn(index,final=True)
                else:
                    self._finish()
            else:
                self._finish()
        elif self.state['miasma'] <= self.state['civ']+1 and not self.rules.get('options',{}).get('solo'):
            self._begin_final(index,'tracks')
        elif all(other['passed'] for other in self.state['players']):
            if self.state['max_rounds'] and self.state['round']>=self.state['max_rounds']:
                self._begin_final(index,'round_limit')
            else:
                self._season()
        else:
            self._next_turn(index)

    def _full__play(self,p,action,free=False):
        card_id = action.get('card')
        if type(card_id) is not int or card_id not in self.cards or card_id not in p['hand']:
            raise ValueError('手中没有这张事件卡。')
        card = self.cards[card_id]
        if not card.get('available',False):
            raise ValueError(card.get('unavailable_reason') or '该事件卡暂未开放。')
        req={} if action.get('_ignore_requirements') else {'tags':card.get('requirements',{}).get('tags',{})} if action.get('_ignore_non_tag_requirements') else card.get('requirements',{})
        if not self._requirements(p,req,True):
            raise ValueError('尚未满足事件卡的前置条件。')
        strength = action.get('strength',0)
        if type(strength) is not int or strength<0 or (strength and (free or not (card.get('can_trans') or self._has_passive(p,'strength_as_gold')))):
            raise ValueError('此卡不能使用所选力量折抵。')
        ignore = action.get('_ignore_extra',False)
        multiplier = 2 if action.get('double') else 1
        count = 0 if ignore else card.get('consume_piece',0)*multiplier
        tile_pot = min(count,p['pot']) if self._has_passive(p,'tile_potion_payment') and p.get('prefer_pot') else max(0,count-len(p['tiles'])) if self._has_passive(p,'tile_potion_payment') else 0
        count -= tile_pot
        pieces = action.get('pieces',p['tiles'][:count])
        if not isinstance(pieces,list) or len(pieces)!=count or Counter(pieces)-Counter(p['tiles']):
            raise ValueError('请选择所需数量的持有迷宫板块。')
        costs = Counter(action.get('_ability_costs',{}))
        if not ignore:
            costs.update({k:v*multiplier for k,v in card.get('costs',{}).items()})
        costs.update(pot=tile_pot)
        discount = action.get('_discount',0)
        maximum = 0 if free else (max(0,card['price']*multiplier-discount)+4)//5
        if strength > maximum:
            raise ValueError('力量折抵超过费用上限，本次最多使用%s点力量。' % maximum)
        costs.update(gold=0 if free else max(0,card['price']*multiplier-discount-5*strength),strength=strength)
        for tile in pieces:
            p['tiles'].remove(tile)
            self._emit(p,'consume_tile',dict(tile=tile))
        self._pay(p,costs)
        p['hand'].remove(card_id)
        p['played'].append(card_id)
        source = self._source(p,len(p['played'])-1)
        context = dict(origin='card',uid=source['uid'],consumed=pieces,discounted=bool(free or discount),
                       price=card['price'],has_point=bool(card.get('point') or card.get('scoring')))
        original_civ = self.state['civ']
        self._log('%s打出事件卡《%s》。' % (p['name'],card['name']),p)
        self._gain_tags(p,card.get('tags',[]),store=False,origin='card')
        self._emit(p,'play',context)
        context['on_play']=True
        effects = {k:deepcopy(v) for k,v in card.items() if k not in ('costs','tags')}
        self._effects(p,effects,dict(action,_source=source,_context=context))
        for cond in card.get('conditional',[]):
            if cond.get('civ_min',1)<=original_civ<=cond.get('civ_max',original_civ) and self._requirements(p,cond.get('requirements',{})):
                self._effects(p,cond.get('effect',{}),dict(action,_source=source,_context=context))

    def _full__development_payment(self,p,count,action,free=False):
        spend = action.get('festival', {})
        if not isinstance(spend, dict):
            raise ValueError('庆典抵扣参数不正确。')
        options = self.rules['options']
        if spend and not (options['forest'] or options['festival_preparation']):
            raise ValueError('本局没有庆典碎片。')
        selected = action.get('slots', [])
        for key, amount in spend.items():
            if key not in selected or key not in self.DEVELOPMENT_FESTIVAL_CAPS or type(amount) is not int or amount < 0:
                raise ValueError('只能为选中的金币、力量或秘药发展条件使用庆典。')
            if amount > self.DEVELOPMENT_FESTIVAL_CAPS[key]:
                raise ValueError('庆典抵扣超过费用。')
        total = sum(spend.values())
        if total > p['festival_tokens']:
            raise ValueError('庆典碎片不足。')
        if free and total:
            raise ValueError('免费发展无需支付庆典。')
        if type(count) is not int or count<1 or p['affection']+count>5:
            raise ValueError('发展次数超出可解锁的好感度。')
        slots = self.rules['development_slots']
        if not isinstance(selected,list) or len(selected)!=count or any(type(s) is not str for s in selected) or len(set(selected))!=count or any(s not in slots or s in p['developed'] for s in selected):
            raise ValueError('请选择尚未解锁且不重复的发展条件。')
        costs = Counter()
        if not free:
            budget = dict(p)
            if spend:
                self._credit_festival(budget, spend)
            for slot in selected:
                if not self._requirements(budget,slots[slot].get('requirements',{})):
                    raise ValueError('尚未满足发展条件。')
                costs.update(slots[slot].get('costs',{}))
        return spend, costs

    def _full__develop(self,p,count,action,free=False):
        spend, costs = self._development_payment(p,count,action,free)
        if spend:
            self._credit_festival(p, spend)
        self._pay(p,costs)
        p['hand'].extend(self._draw(count))
        hero = HEROES[p['hero']]
        for slot in action['slots']:
            p['developed'].append(slot)
            p['affection'] += 1
            p['available'] += 1
            p['strength'] += hero.get('passive',{}).get('on_affection_strength',0)
            self._emit(p,'affection')
            level = {2:2,5:3}.get(p['affection'])
            if level:
                p['hero_level'] = level
                upgrade = deepcopy(hero.get('upgrade%s'%level,{}))
                special = []
                if 'claim_hidden_star' in upgrade or upgrade.get('claim_hidden_tile'):
                    special.append(dict(op='claim_replace',concealed=True,reduce_miasma=True))
                if 'claim_achievement_discount' in upgrade:
                    special.append(dict(op='achievement',discount=upgrade['claim_achievement_discount']))
                self._enqueue(p,[dict(op='effect',effect=upgrade)]+special,dict(player=p['id'],hero=p['hero']))
                self._emit(p,'upgrade',dict(level=level))

    def _full__potion(self,p,action):
        error = use_error(self,p,action)
        if error:
            raise ValueError(error)
        option = action.get('option')
        potion = POTIONS[option]
        self._pay(p,{'pot':potion['cost']})
        if not action.get('_preserve_slot') and option not in self.state['potions_used']:
            self.state['potions_used'].append(option)
        if option=='free_card':
            self._enqueue(p,[dict(op='play',free=True)],action.get('_source'))
        elif option=='build':
            # 秘药据点化必须完成一次建设：前置检查已保证至少有一个付得起的目标，
            # 不再允许略过（旧版可选略过会被白扣秘药）。
            self._enqueue(p,[dict(op='build',free=True,optional=False)],action.get('_source'))
        else:
            self._effects(p,potion.get('effect',{}),action)

    def _full__achievement(self,p,action,discount=0):
        self._core__achievement(p,action,discount)
        self._emit(p,'achievement')

    def _full__take_loot(self,p,loot_id,action=None):
        action = action or {}
        loot = TILES[loot_id]
        p['tiles'].append(loot_id)
        effects = {k:v for k,v in loot.items() if k!='tags'}
        self._gain_tags(p,loot.get('tags',[]),store=False,origin='tile')
        self._effects(p,effects,action)
        if self.state['phase']!='final' and not action.get('no_miasma'):
            self.state['miasma'] = max(0,self.state['miasma']-loot.get('star',0))
        self._emit(p,'gain_tile',dict(hole=bool(loot.get('ishole')),tile=loot_id))
        if loot.get('treasure'):
            self._enqueue(p,[dict(op='treasure')],action.get('_source'))

    def _full__bases(self,p):
        return self._core__bases(p)+int(bool(p.get('lab')))

    def _full_build_cost(self,player_id,tile_id):
        p, cell = self._player(player_id), self._cell(tile_id)
        if cell['owner']!=player_id or cell['base']:
            raise ValueError('只能在自己尚未建设据点的领地建设。')
        neighbors = [n for n in self._neighbors(cell) if n['base'] and (n['owner']!=player_id or not self._has_passive(p,'own_base_no_surcharge'))]
        labs = self._adjacent_labs(cell)
        if self._has_passive(p,'own_base_no_surcharge'):
            labs = [other for other in labs if other['id']!=player_id]
        return self.rules['build_cost']+self.rules['adjacent_base_cost']*(len(neighbors)+len(labs))

    def _full__build(self,p,tile_id,free=False,no_surcharge=False):
        cost = self.build_cost(p['id'],tile_id)
        if no_surcharge:
            cost = self.rules['build_cost']
        self._pay(p,{'gold':max(0,cost-self.rules['build_cost']) if free else cost})
        self._cell(tile_id)['base'] = True
        p['build_serial'] = p.get('build_serial', 0) + 1
        self._emit(p,'build')

    def _full__adjacent_labs(self,cell):
        return [p for p in self.state['players'] if p.get('lab') and self._hex_distance(cell,p['lab'])==1]

    def _full__remote_discount(self,cell):
        if any(n['owner'] is not None for n in self._neighbors(cell)):
            return None
        for other in self.state['players']:
            for _,card,_ in self._active_cards(other):
                passive = card.get('global_passive',{})
                if passive.get('remote_region') == self._region(cell):
                    return passive.get('remote_discount',0)
        return None

    def _full_can_explore(self,player_id,tile_id,allow_hole=False):
        try:
            p,cell = self._player(player_id),self._cell(tile_id)
        except ValueError:
            return False
        if self._tile_locked(cell) or cell['owner'] is not None or (p['available']<=0 and not p.get('lab_ready')):
            return False
        if cell['revealed'] and TILES[cell['loot']].get('ishole') and not allow_hole and not self._has_passive(p,'claim_holes'):
            return False
        return len(self._neighbors(cell))<6 or any(n['owner']==player_id for n in self._neighbors(cell)) or any(x['id']==player_id for x in self._adjacent_labs(cell)) or self._remote_discount(cell) is not None

    def _full__exploration_cost(self,p,cell,stars,was_revealed,discount=0,flash=False,explain=False):
        neighbors = sum(self._visible_stars(n) for n in self._neighbors(cell) if n['owner'] is None)
        value = 5*((0 if flash and not cell.get('boss') else stars)+neighbors)
        star_discounts=[]
        for passive in self._passives(p):
            if was_revealed:
                discount += passive.get('explore_revealed_discount',0)
            threshold = passive.get('explore_stars_discount',{})
            if stars >= threshold.get('min',10**9):
                discount += threshold.get('discount',0)
                star_discounts.append(dict(min=threshold['min'],amount=threshold.get('discount',0)))
            region = passive.get('explore_region_discount',{})
            if region.get('region')==self._region(cell):
                discount += region.get('discount',0)
            if was_revealed and TILES[cell['loot']].get('point',0)>0:
                discount += passive.get('explore_point_discount',0)
            if any(n['base'] and n['owner']==p['id'] for n in self._neighbors(cell)) or any(x['id']==p['id'] for x in self._adjacent_labs(cell)):
                discount += passive.get('explore_adjacent_base_discount',0)
        discount += self._remote_discount(cell) or 0
        total=max(10,value-discount)
        if explain:
            return dict(raw_gold=value,discount=discount,gold=total,minimum_adjustment=max(0,10-(value-discount)),
                        target_stars=stars,star_discounts=star_discounts)
        return total

    def _full_explore_preview(self,player_id,tile_id,strength=0):
        p,cell = self._player(player_id),self._cell(tile_id)
        if type(strength) is not int or not 0<=strength<=p['strength']:
            raise ValueError('力量数量无效。')
        stars = self._visible_stars(cell)
        known = cell['revealed']
        possible = [t.get('star',0) for t in TILES.values()]
        cost = lambda n:max(0,self._exploration_cost(p,cell,n,known)-5*strength)
        return dict(eligible=self.can_explore(player_id,tile_id),cost=cost(stars),min_cost=cost(stars if known else min(possible)),
                    max_cost=cost(stars if known else max(possible)),uncertain=not known,stars=stars,
                    neighbor_stars=sum(self._visible_stars(n) for n in self._neighbors(cell) if n['owner'] is None),strength=strength)

    def _full__prepare_explore(self,p,task):
        cell = self._cell(task['step']['tile'])
        if not self.can_explore(p['id'],cell['id'],allow_hole=task['step'].get('hole_claim',False)):
            return False
        task['context']['was_revealed'] = cell['revealed']
        if not cell['revealed']:
            cell['revealed'] = True
            self._emit(p,'reveal',dict(hole=bool(TILES[cell['loot']].get('ishole'))))
        if TILES[cell['loot']].get('ishole') and not task['step'].get('hole_claim',False) and not self._has_passive(p,'claim_holes'):
            if task['step'].get('hole_extra',True):
                p['extra_actions'] += 1
            self._log('%s发现了深渊洞穴。' % p['name'],p)
            return False
        return True

    def _full__explore(self,p,action):
        cell = self._cell(action.get('tile'))
        if not self.can_explore(p['id'],cell['id'],allow_hole=action.get('hole_claim',False)):
            raise ValueError('不能探索这个位置。')
        strength,pot = action.get('strength',0),action.get('pot',0)
        if type(strength) is not int or type(pot) is not int or not 0<=strength<=p['strength'] or not 0<=pot<=p['pot']:
            raise ValueError('探索支付资源不足。')
        ratio = action.get('_potion_strength',0)
        if pot and not ratio:
            raise ValueError('本次探索不能以秘药替代力量。')
        flash = action.get('flash',False)
        if type(flash) is not bool or (flash and (not self._has_passive(p,'flash_explore') or p.get('flash',0)<1)):
            raise ValueError('不能使用一闪。')
        lab = action.get('lab',False)
        if type(lab) is not bool or (lab and not p.get('lab_ready')) or (not lab and p['available']<1):
            raise ValueError('需要可用冒险者或浮空实验室。')
        pieces = action.get('pieces',[])
        if not isinstance(pieces,list) or Counter(pieces)-Counter(p['tiles']) or (pieces and not self._has_passive(p,'tiles_as_strength')):
            raise ValueError('不能使用这些板块抵扣探索费用。')
        was_revealed = action.get('_context',{}).get('was_revealed',cell['revealed'])
        cell['revealed'] = True
        if TILES[cell['loot']].get('ishole') and not action.get('hole_claim',False) and not self._has_passive(p,'claim_holes'):
            return 'hole'
        if flash:
            self._pay(p,{'flash':1})
        base_price = self._exploration_cost(p,cell,TILES[cell['loot']].get('star',0),was_revealed,
                                           action.get('_discount',0),flash)
        reduction = 5*(strength+ratio*pot+len(pieces))
        # Each selected unit must contribute. A final indivisible potion may
        # cover a partial remainder, but no whole resource may be wasted.
        if ((strength or pieces) and reduction-5 >= base_price
                or pot and reduction-5*ratio >= base_price):
            raise ValueError('抵扣已足够，请减少多余的力量、秘药或板块。')
        price = max(0,base_price-reduction)
        costs = dict(gold=price,strength=strength,pot=pot)
        if not self._affordable(p,costs):
            p['retreat'] += self.rules['retreat_penalty']
            if cell.get('boss'):
                cell['revealed'] = False
            message = '%s探索失败，声望-%s（累计撤退扣分%s）。' % (p['name'],self.rules['retreat_penalty'],p['retreat'])
            self._log(message,p)
            self._feedback('retreat',message,p)
            return 'retreat'
        self._pay(p,costs)
        for tile in pieces:
            p['tiles'].remove(tile)
            self._emit(p,'consume_tile',dict(tile=tile))
        if lab:
            p['lab_ready'] = False
        else:
            p['available'] -= 1
        cell.update(owner=p['id'],base=lab,lab=lab)
        loot = cell['loot']
        if self.state['phase']!='final':
            self.state['miasma'] = max(0,self.state['miasma']-TILES[loot].get('star',0))
        reward = dict(op='take_loot',tile=loot)
        discard_reward = sum(x.get('discard_explore_loot_strength',0) for x in self._passives(p))
        if discard_reward:
            self._enqueue(p,[dict(op='branch',options=[dict(label='获得探索板块与奖励',effect=dict(steps=[reward])),
                          dict(label='放弃板块，获得%s力量'%discard_reward,effect=dict(strength=discard_reward))])],action.get('_source'))
        else:
            self._enqueue(p,[reward],action.get('_source'))
        neighbors={n['owner'] for n in self._neighbors(cell) if n['base'] and n['owner'] is not None}
        neighbors.update(other['id'] for other in self._adjacent_labs(cell))
        if neighbors:
            for pid in neighbors|{p['id']}:self._player(pid)['pot']+=1
        self._emit(p,'explore')
        self._log('%s在%s探索成功。' % (p['name'],cell['id']),p)
        self._feedback('explore','%s探索成功。' % p['name'],p)
        return 'explored'

    def _full__points(self,p,item):
        points = item.get('point',0)
        for rule in item.get('scoring',[]):
            stat = rule['stat']
            if stat.endswith(':self'):
                meta = item.get('_meta',{})
                key = {'attached:self':'adventurers','attached_tiles:self':'tiles','counters:self':'counters'}[stat]
                value = len(meta.get(key,[])) if key=='tiles' else meta.get(key,0)
            else:
                value = self._stat(p,stat)
            if 'threshold' in rule:
                score = rule.get('point',1) if value>=rule['threshold'] else 0
            else:
                score = value//max(1,rule.get('per',1))*rule.get('point',1)
            points += min(score,rule.get('max',10**9))
        return points + sum(self._tags(p)[tag]*value for tag,value in item.get('point_per_tag',{}).items())

    def _full_score_breakdown(self,player_id):
        p = self._player(player_id)
        active = self._active_cards(p)
        grid = sum(self._region(c)*(2 if c['base'] else 1) for c in self.state['board'] if c['owner']==player_id)
        held = p['tiles']+[t for _,_,m in active for t in m['tiles']]
        return dict(hero=HEROES[p['hero']].get('points',0) if p['hero_level']>=3 else 0,grid=grid,
                    loot=sum(self._points(p,TILES[t]) for t in held),
                    cards=sum(self._points(p,dict(c,_meta=m)) for _,c,m in active),
                    achievements=sum(self._points(p,ACHIEVEMENTS[k]) for k in p['earned_achievements']),
                    reputation=p['reputation'],treasures=sum(self.rules['treasures'][k]['point'] for k in p['treasures']),retreat=-p['retreat'])

    def _full_view(self,player_id=None,reveal=False):
        view = self._core_view(player_id,reveal)
        view['exchange_rate']=self.rules['exchange_rate']
        for cell in view['board']:
            cell['eligible_for'] = [p['id'] for p in self.state['players'] if self.can_explore(p['id'],cell['id'])]
            if player_id is not None:
                if cell['owner']==player_id and not cell['base']:
                    cell['build_gold'] = self.build_cost(player_id,cell['id'])
        for p in view['players']:
            definition = HEROES[p['hero']]
            p['character'],p['variant'] = definition['character'],definition['variant']
            if p.get('face_chosen', True):
                p['research_free'] = definition.get('passive',{}).get('research_free',0)
                p['research_initial_free'] = definition.get('passive',{}).get('initial_research_free',False)
                p['research_initial_limit'] = definition.get('passive',{}).get('initial_research_limit',12 if self.rules['options'].get('solo_difficulty')=='super' else 8)
            else:
                # 黑白面未定：不享受任一面的情报折扣/上限。
                p['research_free'] = 0
                p['research_initial_free'] = False
                p['research_initial_limit'] = 12 if self.rules['options'].get('solo_difficulty')=='super' else 8
            actual = self._player(p['id'])
            p['strength_as_gold'] = self._has_passive(actual, 'strength_as_gold')
            p['tile_potion_payment'] = self._has_passive(actual, 'tile_potion_payment')
            p['double_play'] = bool(definition['passive'].get('double_play'))
        if player_id is not None:
            for p in view['players']:
                if p['id'] == player_id:
                    actual = self._player(p['id'])
                    p['potion_states'] = {key: potion_state(self, actual, key) for key in POTIONS}
                    if 'action_previews' in p:
                        from guild_action_previews import development_preview
                        development = development_preview(self, actual)
                        p['action_previews']['development'] = development
                        view['hints']['develop'] = [
                            key for key in self.rules['development_slots']
                            if any(key in quotes and not quotes[key].get('error')
                                   for quotes in (development['standard'], development['festival']))
                        ]
                    break
        return self._resolution_view(view,player_id,reveal)

    def _full__resolution_init(self):
        self.state.update(effects=[], pending=None, choice_serial=0, instance_serial=0,
                          action_frame=None, final_bonus_started=False)
        for p in self.state['players']:
            p.update(card_states=[], extra_actions=0, first_action_round=0,
                     lab=None, lab_ready=False, private_tiles={}, gold_payment_strength=0)
            for key in ('wisdom', 'flash'):
                p[key] = HEROES[p['hero']].get(key, 0)

    def _full__card_states(self, p):
        # Older in-memory snapshots and developer fixtures have no metadata.
        states = p.setdefault('card_states', [])
        while len(states) < len(p['played']):
            self.state['instance_serial'] = self.state.get('instance_serial', 0) + 1
            states.append(dict(uid=self.state['instance_serial'], face_down=False,
                               adventurers=0, tiles=[], counters=0))
        return states

    def _full__source(self, p, index):
        return dict(player=p['id'], uid=self._card_states(p)[index]['uid'])

    def _full__source_card(self, source):
        if not source or 'uid' not in source:
            return None
        for p in self.state['players']:
            for i, meta in enumerate(self._card_states(p)):
                if meta['uid'] == source['uid']:
                    return p, i, self.cards[p['played'][i]], meta
        return None

    def _full__active_cards(self, p):
        return [(i, self.cards[c], meta) for i, (c, meta) in
                enumerate(zip(p['played'], self._card_states(p))) if not meta['face_down']]

    def _full__passives(self, p):
        return [HEROES[p['hero']].get('passive', {})] + [c.get('passive', {}) for _, c, _ in self._active_cards(p)]

    def _full__has_passive(self, p, name):
        return any(x.get(name) for x in self._passives(p))

    def _full__stat(self, p, stat):
        if stat == 'strength_payment_cards':
            return sum(bool(card.get('can_trans')) for _, card, _ in self._active_cards(p))
        if stat == 'extra_cost_cards':
            return sum(bool(c.get('costs') or c.get('consume_piece')) for _, c, _ in self._active_cards(p))
        if stat == 'strength_payment_cards':
            return sum(bool(card.get('can_trans')) for _, card, _ in self._active_cards(p))
        if stat in ('holes', 'holes_or_variable', 'strong_tiles', 'boss_tiles'):
            tiles = p['tiles'] + [t for m in self._card_states(p) if not m['face_down'] for t in m['tiles']]
            if stat == 'holes':
                return sum(bool(TILES[t].get('ishole')) for t in tiles)
            if stat == 'holes_or_variable':
                return sum(bool(TILES[t].get('ishole') or TILES[t].get('variable')) for t in tiles)
            if stat == 'boss_tiles':
                return sum(bool(t == 'boss' or TILES[t].get('boss')) for t in tiles)
            return sum(TILES[t].get('star', 0) >= 2 and t != 'boss' and not TILES[t].get('boss') for t in tiles)
        if stat in ('tiles', 'pieces'):
            return len(p['tiles']) + sum(len(m['tiles']) for m in self._card_states(p) if not m['face_down'])
        if stat == 'earned_achievements':
            return len(p['earned_achievements'])
        if stat == 'untagged':
            return sum(not c.get('tags') and not self._conditional_tags(p, c) for _, c, _ in self._active_cards(p))
        if stat in ('minimum_tags', 'maximum_tags'):
            values = [self._tags(p)[tag] for tag in ('civ', 'gold', 'scrap')]
            return min(values) if stat == 'minimum_tags' else max(values)
        if stat == 'best_event_point':
            # D-014 Phrase百貨：指定一張已打出的正面事件卡，
            # 獲得與該卡目前名聲相同的名聲（含計數/個別卡加減等變動後的值）。
            best = 0
            for _, card, meta in self._active_cards(p):
                rules = [r for r in card.get('scoring', []) if r.get('stat') != 'best_event_point']
                item = dict(card, _meta=meta)
                if len(rules) != len(item.get('scoring', [])):
                    item = dict(item, scoring=rules)
                best = max(best, self._points(p, item))
            return best
        return self._core__stat(p, stat)

    def _full__conditional_tags(self, p, c):
        rule = c.get('conditional_tags', {})
        return rule.get('tags', []) if rule and self._condition(p, rule['condition']) else []

    def _full__tags(self, p):
        result = Counter(p.get('tags', []))
        for _, card, meta in self._active_cards(p):
            result.update(card.get('tags', []))
            result.update(self._conditional_tags(p, card))
            for t in meta['tiles']:
                result.update(TILES[t].get('tags', []))
        for t in p['tiles']:
            result.update(TILES[t].get('tags', []))
        return result

    def _full__condition(self, p, cond, context=None):
        context = context or {}
        if 'not' in cond and self._condition(p, cond['not'], context):
            return False
        if 'any' in cond and not any(self._condition(p, c, context) for c in cond['any']):
            return False
        if 'stat' in cond:
            value = self._stat(p, cond['stat'])
            if value < cond.get('min', cond.get('value', 0)) or value > cond.get('max', float('inf')):
                return False
        if 'round' in cond and self.state['round'] != cond['round']:
            return False
        if 'discounted' in cond and bool(context.get('discounted')) != cond['discounted']:
            return False
        return True

    def _full__requirements(self, p, req, tag_discount=False):
        if not self._core__requirements(p, req, tag_discount):
            return False
        return all(self._stat(p, k) >= req[k] for k in
                   ('holes', 'untagged', 'earned_achievements', 'wisdom', 'flash') if k in req)

    def _full__pay(self, p, costs, preview=False):
        budget = {k: p.get(k, 0) for k in RESOURCES}
        for key, amount in costs.items():
            if key not in RESOURCES or type(amount) is not int or amount < 0:
                raise ValueError('支付数量无效。')
            budget[key] -= amount
        if costs.get('gold',0)>0 and self._has_passive(p,'strength_as_gold'):
            preferred = min(p.get('gold_payment_strength',0),max(0,budget['strength']),(costs['gold']+4)//5)
            budget['strength'] -= preferred
            budget['gold'] = p['gold'] - max(0,costs['gold']-5*preferred)
        # White Skadi can use strength for every gold payment. Explicitly
        # reserved strength costs are deducted first; excess gives no change.
        if budget['gold'] < 0 and self._has_passive(p, 'strength_as_gold'):
            spend = (-budget['gold'] + 4) // 5
            budget['strength'] -= spend
            budget['gold'] = 0
        for key, amount in budget.items():
            if amount < 0:
                raise ValueError(LABELS[key] + '不足。')
        watch = getattr(self, '_card_gold_watch', None)
        if not preview and watch is not None and watch['player'] is p:
            watch['balance'] -= p['gold'] - budget['gold']
        p.update(budget)
        if costs.get('gold',0)>0:
            p['gold_payment_strength'] = 0

    def _full__affordable(self, p, costs):
        # Read-only check, including the white Skadi substitution.
        budget = {k: p.get(k, 0) - costs.get(k, 0) for k in RESOURCES}
        if budget['gold'] < 0 and self._has_passive(p, 'strength_as_gold'):
            budget['strength'] -= (-budget['gold'] + 4) // 5
            budget['gold'] = 0
        return all(v >= 0 for v in budget.values())

    def _full__enqueue(self, p, steps, source=None, context=None, front=False):
        if getattr(self, '_card_gold_watch', None) is not None:
            context = dict(context or {}, card_play=True)
        tasks = [dict(player=p['id'], step=deepcopy(step), source=deepcopy(source),
                      context=deepcopy(context or {})) for step in steps]
        queue = self.state.setdefault('effects', [])
        if front:
            queue[:0] = tasks
        else:
            queue.extend(tasks)

    def _full__emit(self, p, event, context=None):
        context = context or {}
        listeners = [(HEROES[p['hero']], dict(player=p['id'], hero=p['hero']))]
        listeners += [(card, self._source(p, i)) for i, card, _ in self._active_cards(p)]
        for definition, source in listeners:
            for rule in definition.get('triggers', []):
                if rule['event'] != event:
                    continue
                cond = rule.get('condition', {})
                if 'any_tags' in cond and not set(cond['any_tags']).intersection(context.get('tags', [])):
                    continue
                if 'tag' in cond and context.get('tag') != cond['tag']:
                    continue
                if 'any_tag' in cond and context.get('tag') not in cond['any_tag']:
                    continue
                if 'origin' in cond and context.get('origin') != cond['origin']:
                    continue
                if 'hole' in cond and bool(context.get('hole')) != cond['hole']:
                    continue
                if 'price_min' in cond and context.get('price', 0) < cond['price_min']:
                    continue
                if cond.get('has_point') and not context.get('has_point'):
                    continue
                if cond.get('not_self') and context.get('uid') == source.get('uid'):
                    continue
                if 'achievement_total' in cond and len(p['earned_achievements']) != cond['achievement_total']:
                    continue
                self._enqueue(p, [dict(op='effect', effect=rule['effect'])], source, context)

    def _full__gain_tags(self, p, tags, store=True, origin=None):
        self._core__gain_tags(p, tags, store)
        if origin == 'card':
            self._emit(p, 'card_tags', dict(tags=list(tags), origin='card'))
        for tag in tags:
            self._emit(p, 'tag', dict(tag=tag, origin=origin or 'effect'))

    def _full__effects(self, p, effects, action=None):
        action = action or {}
        source, context = action.get('_source'), action.get('_context', {})
        before = {k:p.get(k,0) for k in RESOURCES}
        before_hand, before_civ = len(p['hand']), self.state['civ']
        base = deepcopy(effects)
        steps = base.pop('steps', [])
        affection = base.pop('affection', 0)
        choices = base.pop('choices', [])
        civ_choice = base.pop('civ_choice', [])
        # All proportional gains (including free plays) have one owner: the
        # core arithmetic. Never also settle them in this resolution layer.
        self._core__effects(p, base, action)
        for key in ('wisdom', 'flash'):
            p[key] = max(0, p.get(key, 0) + effects.get(key, 0))
        p['retreat'] = max(0, p['retreat'] + effects.get('retreat', 0))
        if effects.get('civ') and self.state['phase'] != 'final':
            self._emit(p, 'civ', dict(origin=context.get('origin', 'effect')))
        prefix = []
        if affection and p['affection'] < 5:
            prefix.append(dict(op='develop', count=min(5-p['affection'], affection)))
        if choices or civ_choice:
            options = choices or [dict(civ=n) for n in civ_choice]
            prefix.append(dict(op='branch', options=[dict(label=('文明%+d' % e['civ']) if 'civ' in e else '效果%s' % (i+1), effect=e) for i,e in enumerate(options)]))
        self._enqueue(p, prefix + steps, source, context)
        found = self._source_card(source) if source and source.get('uid') else None
        if found:
            changes = ['%s%+d' % (LABELS[k],p.get(k,0)-before[k]) for k in RESOURCES if p.get(k,0)!=before[k]]
            if len(p['hand'])>before_hand:
                changes.append('抽取%s张手牌' % (len(p['hand'])-before_hand))
            if self.state['civ']!=before_civ:
                changes.append('文明%+d' % (self.state['civ']-before_civ))
            if changes:
                self._log('%s的《%s》结算：%s。' % (p['name'],found[2]['name'],'、'.join(changes)),p)

    def _full__prompt(self, task, title, options, minimum=1, maximum=1, optional=False, mode='select'):
        if len(options) < minimum and mode == 'select':
            self._effects(self._player(task['player']), task['step'].get('otherwise', {}),
                          dict(_source=task['source'], _context=task['context']))
            return
        self.state['choice_serial'] = self.state.get('choice_serial', 0) + 1
        self.state['pending'] = dict(id=self.state['choice_serial'], player=task['player'],
            title=title, options=options, min=minimum, max=min(maximum, len(options)) if mode == 'select' else maximum,
            optional=optional, mode=mode, task=task)

    def _full__resolve_choice(self, p, action):
        pending = self.state.get('pending')
        if not pending or pending['player'] != p['id'] or action.get('choice_id') != pending['id']:
            raise ValueError('此选择已更新，或不属于你的公会。')
        selected = action.get('selected', [])
        if not isinstance(selected, list) or any(type(i) is not int for i in selected) or len(set(selected)) != len(selected):
            raise ValueError('请选择有效且不重复的项目。')
        if any(i < 0 or i >= len(pending['options']) for i in selected):
            raise ValueError('所选项目不在当前选项中。')
        skipping = action.get('skip') is True
        if skipping and not pending['optional']:
            raise ValueError('当前效果必须完成选择。')
        if not skipping and pending['mode'] in ('select', 'payment') and not pending['min'] <= len(selected) <= pending['max']:
            raise ValueError('选择数量不符合当前效果。')
        self.state['pending'] = None
        old_queue = self.state['effects']
        self.state['effects'] = []
        task = pending['task']
        context = task['context']
        with self._track_card_gold(p, context.get('card_play') or context.get('on_play')):
            if skipping:
                self._effects(p, task['step'].get('otherwise', {}), dict(_source=task['source'], _context=context))
            else:
                values = [deepcopy(pending['options'][i]['value']) for i in selected]
                self._complete_step(p, task, values, action.get('action', {}))
        self.state['effects'].extend(old_queue)
        self._drain_effects()

    def _full__drain_effects(self):
        while self.state.get('effects') and not self.state.get('pending'):
            task = self.state['effects'].pop(0)
            remaining = self.state['effects']
            self.state['effects'] = []
            self._run_step(self._player(task['player']), task)
            self.state['effects'].extend(remaining)

    def _full__card_option(self, card_id, value=None):
        card = self.cards[card_id]
        # `card` 让客户端用目录内的扫描卡面渲染（image_path 指向的 TTS 图未必随包附带）。
        return dict(value=card_id if value is None else value, card=card_id, label=card['name'], image=card['image_path'])

    def _full__tile_options(self, p):
        return [dict(value=i, label=TILES[t]['name'], image=TILES[t].get('source','images/piece_png/%s.png' % TILES[t]['image'])) for i,t in enumerate(p['tiles'])]

    def _full__flip(self, source):
        found = self._source_card(source)
        if not found or found[3]['face_down']:
            return
        p, i, card, meta = found
        meta.update(face_down=True, adventurers=0, tiles=[], counters=0)
        self._log('%s将《%s》翻至背面。' % (p['name'], card['name']), p)

    def _full__supply(self, p, step, action):
        if step.get('variable'):
            if not self.state.get('variable_supply'):
                self._log('变动板块供应已用完，跳过领取。',p)
                return
            loot = self._draw_variable(placed=False)
        else:
            loot = step.get('tile', 'tile21')
        self._take_loot(p, loot, dict(action, no_miasma=True))

    def _full__run_step(self, p, task):
        before=self._card_effect_counts(p)
        context = task['context']
        with self._track_card_gold(p, context.get('card_play') or context.get('on_play')):
            self._execute_step(p,task)
        self._log_card_effect_counts(p,task,before)

    def _full__nested_discount(self,p,step):
        return step.get('discount',0)+sum(self._stat(p,s) for s in step.get('discount_stats',[]))

    def _full__can_nested_play(self,p,c,step):
        card = self.cards[c]
        if not card.get('available',False):
            return False
        consume = 0 if step.get('ignore_extra') else card.get('consume_piece',0)
        if len(p['tiles'])+(p['pot'] if self._has_passive(p,'tile_potion_payment') else 0) < consume:
            return False
        costs = Counter(step.get('costs',{}))
        if not step.get('ignore_extra'):
            costs.update(card.get('costs',{}))
        price = 0 if step.get('free') else max(0,card['price']-self._nested_discount(p,step))
        if card.get('can_trans'):
            price = max(0,price-5*max(0,p['strength']-costs.get('strength',0)))
        costs['gold'] += price
        if self._has_passive(p,'tile_potion_payment'):
            # Check the two interchangeable resources as one payment pool.
            costs=dict(costs)
            if consume+costs.pop('pot',0)>len(p['tiles'])+p['pot']:return False
        return self._affordable(p,costs)

    def _full__complete_step(self, p, task, values, extra):
        before = self._card_effect_counts(p)
        self._execute_choice_step(p,task,values,extra)
        self._log_card_effect_counts(p,task,before)

    def _full__card_effect_counts(self,p):
        return {'持有迷宫板块':len(p['tiles']),'手牌':len(p['hand']),
                '好感度':p['affection'],'可用冒险者':p['available'],
                '声望奖励':p.get('reputation',0),
                '据点':sum(c['owner']==p['id'] and c['base'] for c in self.state['board']),
                '公开迷宫':sum(bool(c['revealed']) for c in self.state['board'])}

    def _full__log_card_effect_counts(self,p,task,before):
        found=self._source_card(task.get('source'))
        if not found:
            return
        after=self._card_effect_counts(p)
        changes=['%s%+d' % (key,after[key]-before[key]) for key in before if before[key]!=after[key]]
        if changes:
            self._log('%s的《%s》效果：%s。' % (p['name'],found[2]['name'],'、'.join(changes)),p)

    def _full__resolution_view(self, view, player_id, reveal=False):
        view['treasure_rewards'] = {key:dict(data,description=self._treasure_reward(key)) for key,data in self.rules['treasures'].items()}
        view.pop('effects',None)
        view.pop('action_frame',None)
        pending = self.state.get('pending')
        if pending:
            own = pending['player'] == player_id
            view['pending'] = {k:deepcopy(pending[k]) for k in ('id','player')}
            if own:
                view['pending'].update({k:deepcopy(pending[k]) for k in ('title','options','min','max','optional','mode')})
                if pending['mode']=='payment':
                    p = self._player(player_id)
                    step = pending['task']['step']
                    card = self.cards.get(step.get('card'),{})
                    view['pending']['payment'] = dict(
                        strength_max=p['strength'] if step['op']=='explore_payment' else
                            min(max(0,p['strength']-card.get('costs',{}).get('strength',0)),
                                (max(0,card.get('price',0)-self._nested_discount(p,step))+4)//5)
                            if not step.get('free') and (card.get('can_trans') or self._has_passive(p,'strength_as_gold')) else 0,
                        pot_max=p['pot'] if step.get('potion_strength') else 0,
                        flash=bool(step['op']=='explore_payment' and p.get('flash') and self._has_passive(p,'flash_explore')),
                        lab=bool(step['op']=='explore_payment' and p.get('lab_ready')),
                        target=step.get('tile'),card=step.get('card'),discount=self._nested_discount(p,step),
                        free=step.get('free',False),ignore_extra=step.get('ignore_extra',False))
                    if step['op'] == 'explore_payment':
                        cell = self._cell(step['tile'])
                        context = pending['task']['context']
                        cost = lambda flash: self._exploration_cost(p,cell,TILES[cell['loot']].get('star',0),
                            context.get('was_revealed',cell['revealed']),step.get('discount',0),flash)
                        view['pending']['payment'].update(gold_base=cost(False), gold_flash=cost(True),
                            strength_max=min(p['strength'],(cost(False)+4)//5),
                            pot_max=min(p['pot'],(cost(False)+5*step['potion_strength']-1)//(5*step['potion_strength'])) if step.get('potion_strength') else 0,
                            cost_details=self._exploration_cost(p,cell,TILES[cell['loot']].get('star',0),
                                context.get('was_revealed',cell['revealed']),step.get('discount',0),explain=True),
                            flash_cost_details=self._exploration_cost(p,cell,TILES[cell['loot']].get('star',0),
                                context.get('was_revealed',cell['revealed']),step.get('discount',0),True,explain=True),
                            target_name=TILES[cell['loot']]['name'], target_image=TILES[cell['loot']]['source'],
                            potion_strength=step.get('potion_strength',0),
                            tiles_as_strength=self._has_passive(p,'tiles_as_strength'))
            else:
                view['pending']['title'] = '等待对方完成卡牌效果'
                if pending['task']['step']['op']=='explore_payment':
                    view['pending'].update(title='等待对方支付探索资源',target=pending['task']['step']['tile'])
        for player in view['players']:
            own = player['id']==player_id
            if not own and not reveal:
                player.pop('private_tiles',None)
        return view

    def _full__treasure_reward(self, key):
        data = self.rules['treasures'][key]
        parts = ['声望 +%s' % data.get('point',0)]
        parts += ['%s +%s' % (LABELS[k],data[k]) for k in RESOURCES if data.get(k)]
        if data.get('tags'):
            parts.append('三种标记各 +1')
        return ' / '.join(parts)

    def _draw_achievement(self,p,count):
        if self.rules.get('options',{}).get('solo') or self.rules.get('options',{}).get('map_type')=='training':return
        return self._core__draw_achievement(p,count)

    def _card_in_deck(self,card):
        opt=self.rules['options']
        if card.get('special') or not card.get('available',True): return False
        if card.get('requires_dlc') and not opt['labyrinth_events']: return False
        if card.get('expansion') and not opt.get(card['expansion']): return False
        return True

    def _draw_variable(self,placed=True):
        supply=self.state.get('variable_supply',[])
        if not supply: raise ValueError('变动板块供应已用尽。')
        tile=supply.pop()
        if placed and self.rules['options']['solo'] and self.state.get('action_count',0):
            self.state['miasma']+=1
        return tile

    def _make_board(self):
        opt=self.rules['options']; count=len(self.state['players'])
        cells,big=board_layout(opt,count)
        self.state['map_name']=('大深度' if opt['map_type']=='deep' else '训练' if opt['map_type']=='training' else '一般')+('大迷宫' if big else '迷宫')
        self.state['variable_supply']=[k for k,t in TILES.items() if t.get('variable')]
        self._shuffle(self.state['variable_supply'])
        ordinary=[k for k,t in TILES.items() if not t.get('boss') and not t.get('variable') and not t.get('blocked') and k not in ('tile21','tile22')]
        draws=[]
        while len(draws)<len(cells):
            batch=ordinary[:];self._shuffle(batch);draws+=batch
        for c in cells:
            c.update(owner=None,base=False,revealed=c.pop('initially_revealed'))
            variable=c.pop('initial_variable')
            if c['blocked']:
                c.update(loot='blocked',revealed=True,back_star=1)
            elif c['boss']:
                back=2 if big and c['q']==3 else 3
                if opt['map_type']=='training': back=2
                if opt['solo']: back=3 if opt['map_type']=='deep' else 4
                elif opt['hard_boss']: back+=1
                c.update(loot='boss' if back==3 else 'boss%s'%back,revealed=False,back_star=back)
            else:
                c.update(loot=self._draw_variable() if variable else draws.pop(),back_star=2 if variable else 1)
        self.state['board']=cells

    def _setup_variants(self):
        s=self.state;opt=self.rules['options'];count=len(s['players'])
        self.rules['discard_achievement_gold']=5
        s.update(mercenary_supply=7,flags=[],pass_order=[],gems_supply=9,
                 scouts_used=[],scouts=[],festival_slots=[],festival_supply=21,monster_supply=[2]*4)
        for p in s['players']:
            p.update(gems=0,festival_tokens=0,monster_tokens=0,contribution=0,dragon_points=0,mulligan_done=False)
        order=list(range(count));self._shuffle(order)
        starter=opt['start_player']
        s['start_player']=s['turn']=order[0] if starter=='auto' or starter>=count else starter
        if opt['pollution']: s['miasma']=count*12
        if opt['prologue']: s['miasma']=count*(13 if opt['pollution'] else 11)
        if opt['solo']:
            d=opt['solo_difficulty'];p=s['players'][0]
            s.update(civ=3,miasma=dict(beginner=20,advanced=25,expert=25,super=35)[d],start_player=0,turn=0)
            s['potions_disabled']=['strength','knowledge']
            if d=='super':
                p['gold']+=10;p['available']+=1;p['offered']+=self._draw(4)
            prefix='solo_hard_' if d in ('expert','super') else 'solo_normal_'
            s['public_achievements']=[prefix+str(i) for i in range(6)]
            s['achievement_deck']=[]
            p['achievements']=[]
            self.rules['solo_rounds']=6
        if opt['map_type']=='training':
            s['public_achievements']=[];s['achievement_deck']=[]
            for p in s['players']: p['gold']+=6;p['achievements']=[]
        for option,state_key in [('initial_civ','civ'),('initial_miasma','miasma')]:
            if opt[option] is not None:s[state_key]=opt[option]
        if opt['flags'] or (opt['guild_board'] and not opt['solo']):
            s['flags']=[n for n in range(5,s['miasma'],5) if n>s['civ']]
        if opt['festival_preparation']:
            s['festival_slots']=list(range(count-1))
            s['festival_supply']-=count-1
        if opt['forest']:
            coords=[(1,-2),(-1,-1),(2,-1),(-2,1),(1,1),(-1,2)]
            if opt['map_type']=='deep': coords=[(0,-2),(2,-2),(-2,-1),(3,-1),(-1,0),(1,0),(-3,1),(2,1)]
            for c in s['board']:
                if (c['q'],c['r']) in coords and not c['boss'] and not c['blocked']: c['forest']=True
        if opt['dragon']:
            home=next(c for c in s['board'] if c['boss'])['id']
            s['dragon']=dict(tile=home,home=home,eggs=0 if count<3 else 1 if count==3 else 2,active=True)
        self._setup_boards()
        self._setup_heroes()
        self._log('对局设置：%s；%s人；角色候选%s张。'%(s['map_name'],count,opt['hero_draw']))
        if opt['initial_civ'] is not None or opt['initial_miasma'] is not None:
            self._log('自定义初始数值：文明%s；瘴气%s。'%(s['civ'],s['miasma']))
        from guild_draft import setup
        setup(self)

    def _tile_locked(self,c):
        dragon=self.state.get('dragon',{})
        return bool(c.get('blocked') or c.get('forest') or (dragon.get('active') and dragon.get('tile')==c['id']))

    def _visible_stars(self,c):
        if c.get('blocked'): return 1
        if c.get('forest'): return 2
        d=self.state.get('dragon',{})
        if d.get('active') and d.get('tile')==c['id']: return 3
        if c['owner'] is not None: return 0
        return TILES[c['loot']].get('star',0) if c['revealed'] else c.get('back_star',1)

    def _collect_flags(self,p,before):
        if self.state['phase'] not in ('action','final'): return
        civ,miasma=before
        claimed=[n for n in self.state['flags'] if min(civ,self.state['civ'])<=n<=max(civ,self.state['civ']) or min(miasma,self.state['miasma'])<=n<=max(miasma,self.state['miasma'])]
        if not claimed:return
        self.state['flags']=[n for n in self.state['flags'] if n not in claimed]
        if self.rules['options']['guild_board'] and not self.rules['options']['solo']: p['contribution']=min(9,p['contribution']+len(claimed))
        else:p['reputation']+=len(claimed)
        self._log('%s获得%s枚%s。'%(p['name'],len(claimed),'贡献标记' if self.rules['options']['guild_board'] else '旗标'),p)

    def _season(self):
        s=self.state;opt=self.rules['options'];season=s['season'];round_number=s['round']
        if opt['solo'] and round_number>=self.rules['solo_rounds']:
            if not s.get('solo_final_bonus_started'):
                s['solo_final_bonus_started'] = True
                p = s['players'][0]
                passive = HEROES[p['hero']].get('passive',{})
                hero_extra = p['hero_level'] >= passive.get('final_extra_level',99)
                if hero_extra:
                    p['gold'] += passive.get('final_extra_gold',0)
                bonus_extra = 0
                for _,c,m in self._active_cards(p):
                    bonus = c.get('final_bonus') or {}
                    if bonus:
                        p['gold'] += bonus.get('gold',0)
                        bonus_extra += int(bonus.get('action',0))
                        self._log('%s的「%s」发动，获得%s金币并再执行一次主要行动。' % (p['name'],c['name'],bonus.get('gold',0)),p)
                if hero_extra or bonus_extra:
                    p['passed'] = False
                    s['solo_final_action'] = True
                    s['turn'] = 0
                    return
            self._finish();return
        no_bonus=opt['guild_board'] or opt['festival_preparation']
        # The base engine produces spring/summer/autumn once; remove or double
        # only the extra seasonal yield. Winter has no bonus in the base book.
        bonuses={0:('strength',1),1:('pot',1),2:('gold',5)}
        if season in bonuses:
            key,n=bonuses[season]
            for p in s['players']:
                if no_bonus: p[key]-=n
                elif opt['rich_seasons']:p[key]+=n
        self._hero__season()
        self._quest_phase(round_number)
        s['forest_used']=[]
        if opt['pollution'] and round_number==4:
            for p in s['players']:p['available']+=1
            self._log('污染领地：每位公会长获得额外冒险者，第五轮起可用。')
        if opt['rich_seasons'] and season==3 and not no_bonus:
            for p in s['players']:p['hand']+=self._draw(2)
        # Base p12: the start-player marker passes left each round.
        s['pass_order']=[];s['scouts_used']=[]
        if opt['festival_preparation']:
            for slot in range(len(s['players'])-1):
                if slot not in s['festival_slots'] and s['festival_supply']:
                    s['festival_slots'].append(slot);s['festival_supply']-=1
        self._drain_effects()

    def _finish(self):
        if self.rules['options']['guild_board'] and not self.rules['options']['solo'] and not self.state.get('quests_final_done'):
            self.state['quests_final_done']=True
            self._quest_evaluate()
        self._core__finish()
        if self.rules['options']['solo']:
            won=self.state['civ']+1>=self.state['miasma']
            self.state['solo_result']='win' if won else 'loss'
            self.state['winners']=[self.state['players'][0]['id']] if won else []
            score=self.state['scores'][0]['score'];offset=10 if self.rules['options']['solo_difficulty']=='super' else 0
            ranks=['蛇','蜥蜴人','飞龙','龙','巴哈姆特','耶梦加得']
            self.state['solo_rank']=ranks[max(0,min(5,(score-offset)//10-3))]+'级公会' if won else '挑战未达成'
            self._log('单人挑战%s：第%s轮结束，文明%s / 瘴气%s。'%('成功' if won else '失败',self.state['round'],self.state['civ'],self.state['miasma']))

    def _variant_action(self,p,action):
        kind=action['type'];opt=self.rules['options']
        if kind=='hire' and opt['solo']:
            if not self.state['mercenary_supply']: raise ValueError('雇佣兵已全部雇用。')
            self._pay(p,{'gold':15});p['available']+=1;self.state['mercenary_supply']-=1
            self._log('%s支付15金币，雇用1名冒险者。'%p['name'],p)
        elif kind=='monster_hunt' and opt['monster_quests']:
            season=(self.state['season']+1)%4
            if not self.state['monster_supply'][season]: raise ValueError('本季魔兽已被讨伐完毕。')
            self._pay(p,{'strength':2 if season<2 else 3})
            self.state['monster_supply'][season]-=1;p['monster_tokens']+=1
            self._effects(p,[{'gold_pro':5},{'str_pro':1},{'pot':1,'draw':1},{}][season])
        else: return self._optional_variant_action(p,action)

    def _optional_variant_action(self,p,action):
        kind=action['type'];opt=self.rules['options']
        if kind=='scout' and opt['scouts']:
            if sum(s['owner']==p['id'] for s in self.state['scouts'])>=5:raise ValueError('五枚侦查队标记已用完。')
            if not self._scout_targets(p):raise ValueError('没有与自己领地相邻的可侦查板块。')
            options=['gold']+(['strength'] if len(self.state['players'])>=4 else [])
            if not any(k not in self.state['scouts_used'] and self._affordable(p,{k:3 if k=='gold' else 1}) for k in options):raise ValueError('没有可用且付得起的侦查格。')
            self._enqueue(p,[dict(op='scout_pay',payments=[k for k in options if k not in self.state['scouts_used']])])
        elif kind=='forest_purify' and opt['forest']:
            if not any(c['revealed'] and c['owner'] is None and not self._tile_locked(c) and TILES[c['loot']].get('ishole') and any(n['owner']==p['id'] for n in self._neighbors(c)) for c in self.state['board']):raise ValueError('没有与自己领地相邻的可净化洞穴。')
            payment=action.get('payment')
            if payment not in ('strength','festival') or payment in self.state.setdefault('forest_used',[]):raise ValueError('这种净化方式本轮已使用。')
            if payment=='festival':
                if p['festival_tokens']<1:raise ValueError('没有庆典碎片。')
                p['festival_tokens']-=1
            else:self._pay(p,{'strength':2})
            self.state['forest_used'].append(payment)
            self._enqueue(p,[dict(op='purify',adjacent_own=True)])
        elif kind=='dragon_hunt' and opt['dragon']:
            dragon=self.state.get('dragon',{})
            if not dragon.get('active'):raise ValueError('潜行之龙已被击败。')
            cell=self._cell(dragon['tile'])
            if not any(n['owner']==p['id'] for n in self._neighbors(cell)):raise ValueError('必须控制潜行之龙相邻的区域。')
            cost=5*(3+sum(self._visible_stars(n) for n in self._neighbors(cell)))
            if p['gold']+5*p['strength']<cost:raise ValueError('金币与力量不足以讨伐潜行之龙。')
            self._enqueue(p,[dict(op='dragon_pay',cost=cost)])
        else:raise ValueError('当前设置未开放此行动。')

    def _setup_boards(self):
        s=self.state;opt=self.rules['options'];count=len(s['players'])
        s['quests']=[None]*(6 if count<=2 else 9);s['quest_deck']=list(QUESTS)
        self._shuffle(s['quest_deck'])
        stories=list(PROLOGUES);self._shuffle(stories)
        for p in s['players']:
            p['quest_offered']=[];p['prologue_offered']=[];p['prologue']=[]
            if opt['prologue']: p['prologue_offered']=[stories.pop(),stories.pop()]
        if opt['guild_board'] and opt['solo']:
            s['quest_deck']=[q for q in s['quest_deck'] if QUESTS[q].get('allow_solo', True)]
            s['quests']=[dict(card=s['quest_deck'].pop(),done=False) for _ in range(6)]
        allowed=[]
        if opt['alchemy']:
            allowed=['alchemy_gem','alchemy_card']
            if opt['solo'] or count==5: allowed.append('alchemy_scout')
            if not opt['solo']: allowed.append('alchemy_draw' if count==5 else 'alchemy_build')
        s['potions_disabled'] += [k for k in POTIONS if k.startswith('alchemy_') and k not in allowed]
        if opt['all_potions']:
            s['potions_disabled']=[] if opt['alchemy'] else [k for k in POTIONS if k.startswith('alchemy_')]

    def _on_pass(self,p):
        s=self.state;opt=self.rules['options'];i=s['players'].index(p)
        if i not in s['pass_order']:s['pass_order'].append(i)
        if opt['festival_preparation'] and s['festival_slots']:
            self._enqueue(p,[dict(op='festival_pick')])
        if opt['guild_board'] and not opt['solo'] and s['round']<=3 and s['phase']=='action' and any(q is None for q in s['quests']):
            order=len(s['pass_order'])-1
            count=([4,2] if len(s['players'])==2 else [4,3,2,0,0])[order]
            p['quest_offered']=[s['quest_deck'].pop() for _ in range(min(count,len(s['quest_deck'])))]

    @staticmethod
    def _quest_count_matches(items, rule):
        def field(item, path, default):
            for key in path.split('.'):
                if not isinstance(item, dict) or key not in item:
                    return default
                item = item[key]
            return item

        count = sum(
            (not rule.get('has_any') or any(item.get(key) for key in rule['has_any']))
            and all(field(item, key, [] if isinstance(value, list) else None) == value
                    for key, value in rule.get('equals', {}).items())
            and all(field(item, key, 0) >= value for key, value in rule.get('at_least', {}).items())
            for item in items
        )
        return count >= rule.get('min', 1)

    def _quest_met(self, p, number):
        req = QUESTS[number]['requirements']
        if not self._requirements(p, req) or len(p['hand']) < req.get('hand', 0):
            return False
        if 'available' in req and p['available'] != req['available']:
            return False
        if 'board' in req or 'adjacent_opponents' in req:
            controlled = [c for c in self.state['board'] if c['owner'] == p['id']]
            if 'board' in req:
                rule = req['board']
                if not any(self._region(c) == rule['region']
                           and ('base' not in rule or c['base'] == rule['base']) for c in controlled):
                    return False
            if 'adjacent_opponents' in req:
                adjacent = {n['id'] for c in controlled for n in self._neighbors(c)
                            if n['owner'] is not None and n['owner'] != p['id']}
                if len(adjacent) < req['adjacent_opponents']:
                    return False
        if 'held_tiles' in req and not self._quest_count_matches((TILES[t] for t in p['tiles']), req['held_tiles']):
            return False
        return 'event' not in req or self._quest_count_matches(
            (card for _, card, _ in self._active_cards(p)), req['event'])

    def _quest_reward_list(self):
        return QUEST_BOARD['slot_rewards'][str(len(self.state['quests']))]

    def _quest_reward_label(self, index):
        reward = self._quest_reward_list()[index]
        names = {'gold': '金币', 'strength': '力量', 'pot': '秘药', 'draw': '抽牌', 'contribution': '贡献'}
        if not reward:
            return '无额外奖励'
        return '、'.join('%s+%s' % (names[key], amount) for key, amount in reward.items())

    def _quest_evaluate(self, round_number=None):
        rewards = self._quest_reward_list()
        report = []
        for i, q in enumerate(self.state['quests']):
            if not q or q['done']:
                continue
            eligible = [p for p in self.state['players'] if self._quest_met(p, q['card'])]
            for p in eligible:
                reward = dict(rewards[i])
                contribution = QUEST_BOARD['completion_contribution']
                p['contribution'] = min(QUEST_BOARD['max_contribution'],
                                        p['contribution'] + contribution + reward.pop('contribution', 0))
                self._effects(p, reward)
                self._log('%s完成公会委托《%s》，贡献+%s并领取格位奖励。' %
                          (p['name'], QUESTS[q['card']]['name'], contribution), p)
                report.append(dict(player=p['name'], quest=QUESTS[q['card']]['name'],
                                   reward=self._quest_reward_label(i), slot=i + 1))
            if eligible:
                q['done'] = True
        if report:
            self.state['quest_serial'] = self.state.get('quest_serial', 0) + 1
            self.state['quest_report'] = dict(serial=self.state['quest_serial'],
                                              round=round_number if round_number else self.state.get('round', 1),
                                              items=report)

    def _quest_phase(self, round_number):
        opt = self.rules['options']
        if not opt['guild_board']:
            return
        if opt['solo']:
            if 2 <= round_number <= 4:
                self._quest_evaluate(round_number)
            if round_number == 4:
                expired = [q for q in self.state['quests'] if q and not q['done']]
                for q in expired:
                    q['expired'] = True;q['done'] = True
                if expired:
                    self._log('第4季结算：未完成的公会委托全部过期（%s份）。' % len(expired))
            return
        if round_number > 1:
            self._quest_evaluate(round_number)
        for p in sorted(self.state['players'],key=lambda p:len(p['quest_offered']),reverse=True):
            if p['quest_offered']:
                self._enqueue(p,[dict(op='quest_pick')])

    def _dragon_toward(self,p,target):
        dragon=self.state.get('dragon',{})
        if not dragon.get('active'):return
        origin=self._cell(dragon['tile']);goal=self._cell(target)
        distance=self._hex_distance(origin,goal)
        choices=[n for n in self._neighbors(origin) if n['owner'] is None and not n.get('blocked') and not n.get('forest') and self._hex_distance(n,goal)<distance]
        if choices:self._enqueue(p,[dict(op='dragon_move',targets=[n['id'] for n in choices])])

    def _scout_targets(self,p):
        return [c for c in self.state['board'] if c['owner'] is None and not self._tile_locked(c) and not any(s['tile']==c['id'] and s['owner']==p['id'] for s in self.state['scouts']) and any(n['owner']==p['id'] for n in self._neighbors(c))]

    def _quest_slot_label(self, i):
        return '格位%s / %s' % (i + 1, self._quest_reward_label(i))

    def _draw(self,count):
        # Character-only events leave the game when discarded.
        self.state['discard']=[c for c in self.state.get('discard',[]) if not self.cards[c].get('special')]
        return self._core__draw(count)

    def _setup_hero_extras(self, p):
        hero=HEROES[p['hero']]
        p.update(hero_deck=self._draw(hero.get('private_deck',0)),hero_tiles=[],hero_milestones=[],special_adventurer=bool(hero.get('special_adventurer')),special_attached=None)
        reward = hero['passive'].get('hole_reveal_gold', 0)
        if reward:
            p['gold'] += reward * sum(c['revealed'] and TILES[c['loot']].get('ishole', False)
                                      for c in self.state['board'])

    def _setup_heroes(self):
        for p in self.state['players']:
            if p.get('face_chosen', True):
                self._setup_hero_extras(p)
            else:
                # 还没选黑白面：先占位，选面时再补专属牌堆与开场加成。
                p.update(hero_deck=[],hero_tiles=[],hero_milestones=[],special_adventurer=False,special_attached=None)

    def _hero__apply(self,player_id,action):
        p=self._player(player_id)
        if action['type']=='horn_preference':
            if not self._has_passive(p, 'tile_potion_payment') or self.state['phase']=='finished':raise ValueError('不能设置替代支付。')
            pending=self.state.get('pending')
            if pending and pending['player']!=player_id:raise ValueError('请等待其他玩家完成选择。')
            value=action.get('prefer_pot')
            if type(value) is not bool:raise ValueError('支付选项无效。')
            p['prefer_pot']=value;return
        if action['type'] not in ('research','choice','sell_event','discard_achievement','exchange','payment_preference'):
            hero=HEROES[p['hero']]
            if hero.get('first_steps') and not p.get('hero_first_done') and self.state['phase']=='action' and self.state['players'][self.state['turn']]['id']==player_id and not self.state.get('pending'):
                p['hero_first_done']=True
                followup = [dict(op='resume_action',action=action)] if hero.get('resume_first_action',True) else []
                if not followup:
                    self._log('%s先结算首次行动前的能力；结算后重新选择主要行动。'%p['name'],p)
                self._enqueue(p,hero['first_steps']+followup)
                self._drain_effects();return
        # Tile substitution is a payment, never a way to sell tiles for money.
        if action['type']=='exchange' and self._has_passive(p, 'tile_potion_payment') and p['pot']<action.get('amount',1):raise ValueError('兑换金币必须支付实际秘药。')
        return self._full__apply(player_id,action)

    def _hero_draw(self,p,count=1):
        deck=p.get('hero_deck',[])
        p['hand'] += [deck.pop() for _ in range(min(count,len(deck)))]

    def _hero__effects(self,p,effects,action=None):
        bonus = HEROES[p['hero']]['passive'].get('production_bonus')
        before = p[bonus['resource']] if bonus else 0
        self._full__effects(p, effects, action)
        if bonus and (not bonus.get('on_play') or (action or {}).get('_context', {}).get('on_play')):
            p['gold'] += max(0, p[bonus['resource']] - before) * bonus['gold_per']

    def _hero__season(self):
        bonuses = []
        for p in self.state['players']:
            extra = HEROES[p['hero']]['passive'].get('extra_income')
            if extra and self.state['season'] == extra['season'] and self.state['round'] == extra['round']:
                bonuses.append((p, p['gold_pro'], p['str_pro'], p['pot_pro'], extra['gold_cost']))
        self._core__season()
        for p, gold, strength, pot, cost in bonuses:
            p['gold'] = max(0, p['gold'] + gold - cost)
            p['strength'] += strength
            p['pot'] += pot
            self._log('%s的角色能力：额外结算一次产能，再失去%s金币。' % (p['name'], cost), p)

    def _hero__explore(self,p,action):
        before=self.state['miasma'];result=self._full__explore(p,action)
        if result == 'explored':
            passive = HEROES[p['hero']]['passive']
            bonus = passive.get('miasma_bonus')
            if bonus:
                frame = self.state.get('action_frame') or {}
                cap = max(0, bonus['max_per_action'] - frame.get('macaron_gain', 0))
                n = min(max(0, before - self.state['miasma']), cap)
                frame['macaron_gain'] = frame.get('macaron_gain', 0) + n
                p['gold'] += bonus['gold'] * n
                p['gold_pro'] += bonus['gold_pro'] * n
            milestones = passive.get('controlled_milestones')
            if milestones:
                count = self._stat(p, 'controlled')
                for milestone in milestones['counts']:
                    if count >= milestone and milestone not in p['hero_milestones']:
                        p['hero_milestones'].append(milestone)
                        p['pot'] += milestones['pot']
        return result

    def _swap(self,a,b):
        # Move the physical tile and its facing together; coordinates/region remain.
        for k in ('loot','revealed','back_star'):a[k],b[k]=b[k],a[k]
        for p in self.state['players']:
            p['private_tiles'].pop(a['id'],None);p['private_tiles'].pop(b['id'],None)

    def _hero_score_breakdown(self,player_id):
        result=self._full_score_breakdown(player_id);p=self._player(player_id)
        result['loot']+=sum(self._points(p,TILES[t]) for t in p.get('hero_tiles',[]))
        return result

    def _hero_view(self,player_id=None,reveal=False):
        view=self._full_view(player_id,reveal)
        for p in view['players']:
            p['hero_deck_count']=len(p.pop('hero_deck',[]))
        return view

    def _merged__play(self,p,action,free=False):
        card=self.cards.get(action.get('card'),{})
        passive = HEROES[p['hero']]['passive']
        double = action.get('double', False)
        repeat = passive.get('double_play')
        if type(double) is not bool or (double and (
                not repeat or free or action.get('_source')
                or set(repeat['excluded_tags']).intersection(card.get('tags', []))
                or card.get('point', 0) < repeat['min_point'])):
            raise ValueError('此卡不能使用双倍打出。')
        original_civ = self.state['civ']
        self._full__play(p, action, free)
        milestone = passive.get('played_multiple')
        if milestone and len(p['played']) % milestone['per'] == 0:
            p['pot'] += milestone['pot']
            self._log('%s的角色能力：事件总数达到%s的倍数，秘药+%s。' %
                      (p['name'], milestone['per'], milestone['pot']), p)
        if any(card.get('requirements', {}).values()):
            p['gold'] += passive.get('requirements_gold', 0)
        price = card.get('price', -1)
        bonus = passive.get('price_bonus')
        if bonus and price >= 0 and price % bonus['modulo'] in bonus['remainders']:
            p['gold'] += bonus['gold']
            if 'private_draw' in bonus:
                self._hero_draw(p, bonus['private_draw'])
        for _, active, _ in self._active_cards(p):
            bonus = active.get('price_play_bonus')
            if bonus and price % bonus['modulo'] in bonus['remainders']:
                p['gold'] += bonus['gold']
                break
        bonus = passive.get('printed_tags_bonus')
        if bonus and any(set(card.get('tags', [])) == set(tags) for tags in bonus['tags']):
            p['gold'] += bonus['gold']
        if double:
            self._enqueue(p, [dict(op='repeat_play', card=card['id'], civ=original_civ)],
                          self._source(p, len(p['played']) - 1))

    def _play(self, player, action, free=False):
        with self._track_card_gold(player):
            self._merged__play(player, action, free)

    def _merged__gain_tags(self,p,tags,store=True,origin=None):
        self._full__gain_tags(p,tags,store,origin)
        passive = HEROES[p['hero']]['passive']
        p['gold'] += len(tags) * passive.get('gold_per_tag', 0)
        if 'private_draw_tag' in passive:
            self._hero_draw(p, tags.count(passive['private_draw_tag']) * passive['private_draw_per_tag'])

    def _gain_tags(self,p,tags,store=True,origin=None):
        previous=self._tags(p).copy()
        # A newly played card is already in played when its printed tags emit.
        if not store and origin=='card':previous.subtract(tags)
        self._merged__gain_tags(p,tags,store,origin)
        reward = HEROES[p['hero']]['passive'].get('tag_set_gold')
        if reward:
            now = self._tags(p)
            tags = reward['tags']
            earned = min(now[k] for k in tags) - min(previous[k] for k in tags)
            p['gold'] += max(0, earned) * reward['gold']

    def _merged_can_explore(self,player_id,tile_id,allow_hole=False):
        p=self._player(player_id)
        if p['hero_level'] < HEROES[p['hero']]['passive'].get('explore_min_level', 0):return False
        return self._full_can_explore(player_id,tile_id,allow_hole=allow_hole)

    def can_explore(self,player_id,tile_id,allow_hole=False):
        p=self._player(player_id);mode=p.get('_print_explore')
        if mode and self._cell(tile_id).get('boss'):return False
        if mode and mode.get('remote'):
            c=self._cell(tile_id)
            return (c['owner'] is None and not c.get('boss') and not self._tile_locked(c)
                    and (p['available']>0 or p.get('lab_ready'))
                    and (allow_hole or not c['revealed'] or not TILES[c['loot']].get('ishole')))
        return self._merged_can_explore(player_id,tile_id,allow_hole)

    def _merged__exploration_cost(self,p,cell,stars,was_revealed,discount=0,flash=False,explain=False):
        neighbors = sum(self._visible_stars(n) for n in self._neighbors(cell) if n['owner'] is None)
        value = 5*((0 if flash and not cell.get('boss') else stars)+neighbors)
        star_discounts=[]
        for passive in self._passives(p):
            if was_revealed:
                discount += passive.get('explore_revealed_discount',0)
            threshold = passive.get('explore_stars_discount',{})
            if stars >= threshold.get('min',10**9):
                discount += threshold.get('discount',0)
                star_discounts.append(dict(min=threshold['min'],amount=threshold.get('discount',0)))
            region = passive.get('explore_region_discount',{})
            if region.get('region')==self._region(cell):
                discount += region.get('discount',0)
            if was_revealed and TILES[cell['loot']].get('point',0)>0:
                discount += passive.get('explore_point_discount',0)
            if any(n['base'] and n['owner']==p['id'] for n in self._neighbors(cell)) or any(x['id']==p['id'] for x in self._adjacent_labs(cell)):
                discount += passive.get('explore_adjacent_base_discount',0)
        discount += self._remote_discount(cell) or 0
        total=max(10,value-discount)
        if explain:
            return dict(raw_gold=value,discount=discount,gold=total,minimum_adjustment=max(0,10-(value-discount)),
                        target_stars=stars,star_discounts=star_discounts)
        return total

    def _exploration_cost(self,p,cell,stars,was_revealed,discount=0,flash=False,explain=False):
        mode=p.get('_print_explore',{})
        if mode.get('no_star'):stars=0
        if mode.get('point_discount') and self._region(cell)<=mode['discount_max_region']:discount+=mode['point_discount']
        return self._merged__exploration_cost(p,cell,stars,was_revealed,discount,flash,explain)

    def _merged__prepare_explore(self,p,task):
        cell=self._cell(task['step']['tile'])
        if self._has_passive(p, 'swap_before_explore') and not cell['revealed'] and not task['step'].get('chris_checked'):
            task=deepcopy(task);task['step']['chris_checked']=True
            self._enqueue(p,[dict(op='chris_explore_swap',payment=task)])
            return False
        result=self._full__prepare_explore(p,task)
        if not result and TILES[cell['loot']].get('ishole'):
            if task['step'].get('retry_hole'):
                p['extra_actions']=max(0,p['extra_actions']-int(task['step'].get('hole_extra',True)))
                retry = {k:v for k,v in task['step'].items() if k not in ('tile','op','chris_checked')}
                self._enqueue(p,[dict(retry,op='explore',optional=True,retry_hole=True)])
        return result

    def _prepare_explore(self,p,task):
        mode=p.get('_print_explore',{})
        ready=self._merged__prepare_explore(p,task)
        if not ready and mode.get('hole_retry') and TILES[self._cell(task['step']['tile'])['loot']].get('ishole'):
            # The printed retry replaces the hole action, without granting an
            # additional ordinary action on top of the new exploration.
            p['extra_actions']=max(0,p['extra_actions']-1)
            self._enqueue(p,[dict(op='explore',optional=True,hole_extra=False)],task['source'])
        return ready

    def _merged__complete_action_frame(self):
        if self.state.get('pending') or self.state.get('effects'):
            return
        frame = self.state.get('action_frame')
        if not frame:
            return
        p = self._player(frame['player'])
        index = frame['index']
        if (p.get('withdrawn') or p.get('timeout_round') == self.state['round']) and not p['passed']:
            self._on_pass(p)
            p.update(passed=True,extra_actions=0)
            self._drain_effects()
            if self.state.get('pending') or self.state.get('effects'):
                return
        self.state['action_frame'] = None
        if not p['passed'] and p['extra_actions']:
            p['extra_actions'] -= 1
            self.state['sequence_origin'] = frame
            self._log('%s执行额外行动。' % p['name'],p)
            return
        if self.state.pop('solo_final_action',False):
            self._finish()
            return
        if self.state.get('season_pre_actions'):
            self.state['season_pre_actions'].pop(0)
            # Declining the preliminary action does not close the normal turn.
            p['passed'] = bool(p.get('withdrawn') or p.get('timeout_round') == self.state['round'])
            if self.state['season_pre_actions']:
                self.state['turn'] = self.state['season_pre_actions'][0]
            elif all(other['passed'] for other in self.state['players']):
                self._season()
            else:
                self._next_turn(self.state['start_player']-1)
            return
        if frame['phase']=='final':
            self.state['final_remaining'][index] = 0 if p['passed'] else max(0,self.state['final_remaining'][index]-1)
            self.state['final_actions_taken'] += 1
            if any(self.state['final_remaining']):
                self._next_turn(index,final=True)
            elif not self.state.get('final_bonus_started'):
                self.state['final_bonus_started'] = True
                for i,other in enumerate(self.state['players']):
                    level = HEROES[other['hero']].get('passive',{}).get('final_extra_level',99)
                    hero_extra = other['hero_level'] >= level
                    if hero_extra:
                        other['gold'] += HEROES[other['hero']].get('passive',{}).get('final_extra_gold',0)
                    bonus_extra = 0
                    for _,c,m in self._active_cards(other):
                        bonus = c.get('final_bonus') or {}
                        if bonus:
                            other['gold'] += bonus.get('gold',0)
                            bonus_extra += int(bonus.get('action',0))
                            self._log('%s的「%s」发动，获得%s金币并再执行一次主要行动。' % (other['name'],c['name'],bonus.get('gold',0)),other)
                    if hero_extra or bonus_extra:
                        other['passed'] = False
                        self.state['final_remaining'][i] = (1 if hero_extra else 0) + bonus_extra
                if any(self.state['final_remaining']):
                    self._next_turn(index,final=True)
                else:
                    self._finish()
            else:
                self._finish()
        elif self.state['miasma'] <= self.state['civ']+1 and not self.rules.get('options',{}).get('solo'):
            self._begin_final(index,'tracks')
        elif all(other['passed'] for other in self.state['players']):
            if self.state['max_rounds'] and self.state['round']>=self.state['max_rounds']:
                self._begin_final(index,'round_limit')
            else:
                self._season()
        else:
            self._next_turn(index)

    def _complete_action_frame(self):
        self._merged__complete_action_frame()
        if not self.state.get('action_frame') and not self.state.get('pending') and not self.state.get('effects'):
            for p in self.state['players']:p.pop('_print_explore',None)

    def _execute_step(self, p, task):
        step, source, context = task['step'], task['source'], task['context']
        op = step['op']
        action = dict(_source=source, _context=context)
        if op == 'gain_by_untagged':
            p['gold']+=step['gold_per']*(self._stat(p,'untagged')//step['per_untagged']+self._tags(p)[step['tag']])
            return
        if op == 'gain_strength_by_region':
            controlled = any(c['owner']==p['id'] and self._region(c)>=step['min_region'] for c in self.state['board'])
            p['strength'] += step['region_strength'] if controlled else step['strength']
            return
        if op == 'gain_gold_by_tags':
            p['gold']+=min(step['max_gold'],sum(self._tags(p)[k] for k in step['tags']))
            return
        if op == 'refresh_ability_then':
            self._enqueue(p,step['steps'],source)
            p['used']=[u for u in p['used'] if u!='ability']
            return
        if op == 'explore_printed':
            p['_print_explore']=dict(step,remote=False)
            self._enqueue(p,[dict(op='explore',optional=step.get('optional',False),hole_claim=step.get('allow_hole',False))],source)
            return
        if op in ('recall_tile', 'claim_blank_tile', 'build_region'):
            cells=[]
            for c in self.state['board']:
                if self._tile_locked(c) or c.get('boss'):continue
                if op=='recall_tile':eligible=c['owner']==p['id'] and not c['base']
                elif op=='claim_blank_tile':eligible=c['owner'] is None and c['revealed'] and c['loot']==step['tile'] and p['available']>0
                else:eligible=c['owner']==p['id'] and not c['base'] and self._region(c)<=step['max_region']
                if eligible:cells.append(self._board_option(c))
            self._prompt(task,{'recall_tile':'收回一枚已探索冒险者并补为空白','claim_blank_tile':'支配一块空白板块（不限制邻接）','build_region':'将符合条件的区域据点化'}[op],cells,
                         0 if step.get('optional') else 1,step.get('max',1),optional=step.get('optional',False))
            return
        if op == 'attach_tile_bonus':
            options=[dict(value=i,label=TILES[t]['name'],image=TILES[t].get('source')) for i,t in enumerate(p['tiles']) if t!='boss' and not TILES[t].get('boss')]
            self._prompt(task,'放置1块迷宫，获得%s金币及每点名声%s秘药' % (step['gold'], step['pot_per_point']),options)
            return
        if op == 'draw_keep':
            cards=self._draw(step['count']);task['step']['cards']=cards
            self._prompt(task,'免费保留一张初始事件，其余可在情报阶段购买',[self._card_option(c,i) for i,c in enumerate(cards)])
            return
        if op == 'play_facedown_discount':
            options=[]
            for i,cid in enumerate(p['played']):
                if self._card_states(p)[i]['face_down']:
                    check=deepcopy(p);check['hand'].append(cid)
                    if self._can_nested_play(check,cid,dict(discount=step['discount'])):options.append(self._card_option(cid,self._card_states(p)[i]['uid']))
            self._prompt(task,'选择背面事件：按正常条件打出，金币费用减少%s' % step['discount'],options,optional=True)
            return
        if op == 'develop_with_civ_cost':
            options=[dict(value=k,label=k) for k,v in self.rules['development_slots'].items() if k not in p['developed']]
            if not self._affordable(p,dict(gold=step['cost']+self.state['civ'])):raise ValueError('需要%s＋当前文明值的金币。' % step['cost'])
            self._prompt(task,'选择符合条件的发展格，冒险者留在懒散生活上',options)
            return
        if op == 'finish_attached':
            for i,card,meta in self._active_cards(p):
                if card.get('printed_code')==step['card_code']:
                    n=meta['adventurers'];meta['adventurers']=0;p['available']+=n
                    self._effects(p,{key: amount*n for key, amount in step['per_adventurer'].items()},dict(_source=source))
                    self._flip(self._source(p,i));break
            self._effects(p,step['effect'],dict(_source=source))
            return
        if op == 'all' and (self.rules['options']['solo']):
            return
            return
        if op == 'gain_gem':
            if self.state['gems_supply']:
                self.state['gems_supply']-=1;p['gems']+=1
            return
            return
        if op == 'prologue_pick':
            solo=self.rules['options']['solo']
            self._prompt(task,'选择序章'+(' / 每张支付10金币，可不选' if solo else ' / 选择一张'),
                [dict(value=i,label=PROLOGUES[i]['name'],image=PROLOGUES[i]['source']) for i in p['prologue_offered']],0 if solo else 1,2 if solo else 1)
            return
        if op in ('draw_select', 'story_library'):
            cards=step.get('cards')
            if cards is None:
                cards=self._draw(step['count'] if op=='story_library' else step.get('count',4))
                task=deepcopy(task);task['step']['cards']=cards
            self._prompt(task,'选择加入手牌'+(' / 未选卡背面打出，各获得%s金币产能' % step['gold_pro_per'] if op=='story_library' else ''),
                [self._card_option(c,i) for i,c in enumerate(cards)],0 if op=='story_library' else min(step.get('keep',1),len(cards)),len(cards) if op=='story_library' else min(step.get('keep',1),len(cards)))
            return
        if op == 'quest_pick':
            if not any(q is None for q in self.state['quests']):p['quest_offered']=[];return
            self._prompt(task,'选择一项公会委托放上公告板',[dict(value=i,label=QUESTS[i]['name'],image=QUESTS[i]['source']) for i in p['quest_offered']])
            return
        if op == 'quest_place':
            self._prompt(task,'选择委托格位',[dict(value=i,label=self._quest_slot_label(i)) for i,q in enumerate(self.state['quests']) if q is None])
            return
        if op == 'festival_pick':
            self._prompt(task,'休店 / 领取一枚庆典碎片',[dict(value=i,label=('查看4张保留2张' if i==0 and len(self.state['players'])>=3 else '查看3张保留1张' if i==(1 if len(self.state['players'])>=3 else 0) else '庆典碎片')) for i in self.state['festival_slots']])
            return
        if op == 'scout_pay':
            self._prompt(task,'派遣侦查队 / 选择本轮未使用的费用',[dict(value=k,label='支付3金币' if k=='gold' else '支付1力量') for k in step['payments'] if p[k]>=(3 if k=='gold' else 1)])
            return
        if op == 'scout_target':
            self._prompt(task,'选择与自己控制区域相邻的迷宫',[self._board_option(c) for c in self._scout_targets(p)])
            return
        if op == 'dragon_move':
            self._prompt(task,'选择潜行之龙靠近目标的方向',[self._board_option(self._cell(cid)) for cid in step['targets'] if self._cell(cid)['owner'] is None])
            return
        if op == 'dragon_pay':
            cost=step['cost']
            self._prompt(task,'讨伐潜行之龙 / 总费用%s金币，1力量抵5金币'%cost,[dict(value=n,label='支付%s力量＋%s金币'%(n,max(0,cost-5*n))) for n in range(min(p['strength'],(cost+4)//5)+1) if p['gold']>=max(0,cost-5*n)])
            return
        if op == 'clear_forest':
            self._prompt(task,'据点建设 / 可移除一片相邻魔之森',[self._board_option(c) for c in self._neighbors(self._cell(step['tile'])) if c.get('forest')],optional=True)
            return
        if op == 'resume_action':
            return self._apply(p['id'], step['action'])
            return
        if op == 'discount_by_production':
            options=[]
            for n in range(min(step['max'],p['gold_pro'])+1):
                payment=dict(discount=step['discount_per']*n,costs=dict(gold_pro=n))
                if any(self._requirements(p,self.cards[c].get('requirements',{}),True) and self._can_nested_play(p,c,payment) for c in p['hand']):
                    options.append(dict(value=n,label='产能 −%s / 打出费用 −%s'%(n,step['discount_per']*n)))
            self._prompt(task,'减少多少金币产能来打出事件？',options)
            return
        if op == 'refresh_actions':
            options=[]
            if 'ability' in p['used']:options.append(dict(value='hero',label='恢复看板娘特别行动',image=HEROES[p['hero']]['source'][2]))
            options += [self._card_option(c,m['uid']) for c,m in zip(p['played'],self._card_states(p)) if not m['face_down'] and m.get('used_round')==self.state['round']]
            self._prompt(task,'移除至多%s张卡上的使用完毕标记' % step['max'], options, 0, step['max'], optional=True)
            return
        if op == 'explore_discount':
            self._enqueue(p,[dict(op='explore',discount=step['retreat_discount'] if p['retreat']>0 else 0)],source,ctx)
            return
        if op == 'draw_play_free':
            cards=self._draw(step['count'])
            self._log('%s公开牌库顶：%s。'%(p['name'],'、'.join(self.cards[c]['name'] for c in cards)),p)
            task['step']['cards']=cards
            self._prompt(task,'选择一张公开事件，无视打出费用与条件打出',[self._card_option(c,i) for i,c in enumerate(cards)])
            return
        if op == 'draw_use_effect':
            cards=self._draw(step['count'])
            self._log('%s公开牌库顶：%s。'%(p['name'],'、'.join(self.cards[c]['name'] for c in cards)),p)
            task['step']['cards']=cards
            self._prompt(task,'选择一张公开事件，使用其「打出时效果」',[self._card_option(c,i) for i,c in enumerate(cards)])
            return
        if op == 'draw_to_three':
            n=max(0,step['hand_size']-len(p['hand']));cards=self._draw(n);p['hand']+=cards;p['gold']+=step['gold_per']*len(cards)
            return
        if op == 'all_tags_gold':
            p['gold'] += step['gold_per'] * sum(self._tags(p).values())
            return
        if op == 'repeat_play':
            found=self._source_card(source)
            if found and not found[3]['face_down']:
                card=self.cards[step['card']];action=dict(_source=source,_context=dict(origin='card',on_play=True))
                self._effects(p,{k:deepcopy(v) for k,v in card.items() if k not in ('costs','tags')},action)
                for rule in card.get('conditional',[]):
                    if rule.get('civ_min',1)<=step.get('civ',self.state['civ'])<=rule.get('civ_max',10**9) and self._requirements(p,rule.get('requirements',{})):
                        self._effects(p,rule.get('effect',{}),action)
            return
        if op in ('restore_cards', 'return_played', 'repeat_card'):
            options=[self._card_option(c,m['uid']) for c,m in zip(p['played'],self._card_states(p)) if op=='return_played' or m['face_down']==(op=='restore_cards')]
            self._prompt(task,dict(restore_cards='将背面事件翻回正面（不执行打出效果）',return_played='收回一张事件到手牌',repeat_card='再结算一张事件的打出效果')[op],options,maximum=step.get('max',1),optional=True)
            return
        if op == 'recall_attached':
            for m in self._card_states(p):p['available']+=m['adventurers']-int(p.get('special_attached')==m['uid']);m['adventurers']=0
            p['special_adventurer']=True;p['special_attached']=None
            return
        if op == 'attach_tile_to_hero':
            self._prompt(task, '将一块板块放在看板娘上，获得%s金币' % step['gold'], self._tile_options(p))
            return
        if op == 'consume_tiles' and (self._has_passive(p, 'tile_potion_payment')):
            options=self._tile_options(p)+[dict(value='pot%s'%i,label='支付1秘药代替板块') for i in range(p['pot'])]
            self._prompt(task,'支付板块 / 秘药也可代替',options,step.get('min',1),step.get('max',1),step.get('optional',False))
            return
        if op == 'sacrifice_tile_play':
            if not self._affordable(p,step['costs']) or not p['tiles']:raise ValueError('无法支付打出前的额外费用。')
            check=deepcopy(p);self._pay(check,step['costs'],preview=True);check['tiles']=check['tiles'][1:]
            if not any(self.cards[c]['price']<=step['price_max'] and self._can_nested_play(check,c,dict(free=True)) for c in p['hand']):
                raise ValueError('没有费用%s以下且能支付额外费用的手牌。' % step['price_max'])
            self._prompt(task,'先支付一个迷宫板块',self._tile_options(p))
            return
        if op == 'play_discount_by_tiles':
            self._enqueue(p, [dict(op='play', discount=self._stat(p, 'pieces') * step['discount_per'])], source)
            return
        if op == 'play_extra_gold':
            self._enqueue(p, [dict(op='play', filter=dict(extra_cost=True), on_success=step['on_success'], optional=True)], source)
            return
        if op == 'build_tag_discount':
            discount=min(step['max_discount'],step['discount_per']*self._tags(p)[step['tag']])
            choices=[]
            for cell in self.state['board']:
                if cell['owner']==p['id'] and not cell['base']:
                    price=self.build_cost(p['id'],cell['id'])-discount
                    if self._affordable(p,dict(gold=price)):choices.append(dict(self._board_option(cell),label='建设 / %s金币'%price))
            if not choices:raise ValueError('没有可建设且付得起费用的领地。')
            self._prompt(task,'选择建设据点的位置',choices)
            return
        if op in ('swap_tiles', 'explore_swap'):
            target=step.get('payment',{}).get('step',{}).get('tile')
            cells=[c for c in self.state['board'] if c['owner'] is None and not c.get('boss') and not self._tile_locked(c)
                   and c['id']!=target and not (c['revealed'] and TILES[c['loot']].get('ishole')) and (c['revealed'] or op=='swap_tiles')]
            self._prompt(task,'选择交换位置的迷宫（可选0个继续原地探索）' if target else '选择交换的两个迷宫',[self._board_option(c) for c in cells],0 if target else 2,1 if target else 2,optional=not bool(target))
            return
        if op == 'attach_adventurer' and (p.get('special_adventurer')):
            options=[dict(value=i,label='安置%s名冒险者（优先使用专用冒险者）'%i) for i in range(1,min(p['available']+1,step.get('max',1))+1)]
            self._prompt(task,'选择安置数量',options,optional=step.get('optional',False))
            return
        if op == 'effect':
            self._effects(p, step['effect'], action)
            return
        if op == 'take_loot':
            self._take_loot(p,step['tile'],dict(action,no_miasma=True))
            return
        if op == 'if':
            if self._condition(p, step['condition'], context):
                self._effects(p, step.get('effect', {}), action)
            return
        if op == 'all':
            for other in self.state['players']:
                self._enqueue(other, [dict(op='effect', effect=step['effect'])], source, context)
            return
        if op == 'branch':
            self._prompt(task, '选择卡牌效果', [dict(value=i, label=o['label']) for i,o in enumerate(step['options'])], optional=step.get('optional', False))
            return
        if op == 'pay_resource':
            resource = step['resource']
            options = [dict(value=n, label='支付%s%s' % (n,LABELS[resource]))
                       for n in range(step.get('min',1),step.get('max',1)+1)
                       if self._affordable(p,{resource:n})]
            self._prompt(task, '选择支付数量', options, optional=step.get('optional',False))
            return
        if op == 'draw_achievement_select':
            deck = self.state['achievement_deck']
            drawn = [deck.pop() for _ in range(min(step['count'],len(deck)))]
            if drawn:
                task = deepcopy(task)
                task['step']['drawn'] = drawn
                keep = min(step.get('keep',1),len(drawn))
                self._prompt(task, '选择保留的成就卡', [dict(value=k,label=ACHIEVEMENTS[k]['name'],
                    image=ACHIEVEMENTS[k].get('source')) for k in drawn],keep,keep)
            return
        if op == 'supply':
            self._supply(p, step, action)
            return
        if op == 'treasure':
            self._prompt(task, '开启宝箱 / 选择宝物奖励', [dict(value=t, label=self.rules['treasures'][t]['name'],
                         description=self._treasure_reward(t)) for t in self.state['treasure_pool']])
            return
        if op == 'counter':
            found = self._source_card(source)
            if found and not found[3]['face_down']:
                found[3]['counters'] += step.get('count', 1)
            return
        if op == 'extra_action':
            p['extra_actions'] += step.get('count', 1)
            if step.get('explore_discount'):
                p['next_explore_discount'] = int(step['explore_discount'])
                self._log('获得效果：下一次探索必要成本-%s。' % step['explore_discount'], p)
            return
        if op == 'pass_out':
            if not p['passed']:
                p.update(passed=True, extra_actions=0)
                self._log('%s选择Pass，获得金币并休店：本季无法再行动。' % p['name'], p)
            return
        if op == 'return_special':
            for i, card, meta in self._active_cards(p):
                if card['name'] == step['name']:
                    p['hand'].append(p['played'].pop(i))
                    p['card_states'].pop(i)
                    break
            return
        if op == 'pass_left':
            found = self._source_card(source)
            if found:
                owner, i, card, meta = found
                target = self.state['players'][(self.state['players'].index(owner)+1) % len(self.state['players'])]
                if target is not owner:
                    target['played'].append(owner['played'].pop(i))
                    target['card_states'].append(owner['card_states'].pop(i))
            return
        if op == 'flip':
            if step.get('self') and not step.get('optional'):
                self._flip(source)
            else:
                options = [self._card_option(p['played'][i], meta['uid']) for i,card,meta in self._active_cards(p)
                           if not step.get('self') or (source and meta['uid'] == source.get('uid'))]
                self._prompt(task, '选择翻至背面的事件卡（不能翻回）', options, step.get('min', 1), step.get('max', 1), step.get('optional', False))
            return
        if op in ('discard_draw', 'discard_gain', 'play_facedown'):
            self._prompt(task, '选择手牌：' + {'discard_draw':'弃牌后补抽', 'discard_gain':'弃牌获得资源', 'play_facedown':'背面打出'}[op],
                         [self._card_option(c, i) for i,c in enumerate(p['hand'])], step.get('min', 1),
                         len(p['hand']) if step.get('all_hand') else step.get('max', step.get('count', 1)), step.get('optional', False))
            return
        if op == 'attach_adventurer':
            options = [dict(value=i, label='安置%s名未使用冒险者' % i) for i in range(1,min(p['available'],step.get('max',1))+1)]
            self._prompt(task, '把冒险者放在卡上；翻面后不会返还', options, optional=step.get('optional', False))
            return
        if op in ('consume_tiles', 'attach_tile'):
            if not self._affordable(p, step.get('costs', {})):
                return
            self._prompt(task, '选择' + ('支付的迷宫板块' if op=='consume_tiles' else '放在卡上的迷宫板块'),
                         self._tile_options(p), step.get('min',1), step.get('max',1), step.get('optional',False))
            return
        if op == 'consumed_bonus':
            for tile in context.get('consumed', []):
                data = TILES[tile]
                if step.get('stars_resource'):
                    self._effects(p, {step['stars_resource']:data.get('star',0)}, action)
                if data.get('ishole'):
                    self._effects(p, step.get('hole_bonus', {}), action)
                if data.get('star',0) >= step.get('star_min',10**9):
                    self._effects(p, step.get('effect', {}), action)
            return
        if op == 'pay_effect':
            costs = step.get('costs', {})
            possible = self._affordable(p, costs)
            if step.get('can_trans'):
                possible = possible or self._affordable(p, dict(costs, gold=max(0,costs.get('gold',0)-5*p['strength'])))
            if not possible:
                self._effects(p, step.get('otherwise', {}), action)
                return
            label = '、'.join('%s%s' % (v,LABELS[k]) for k,v in costs.items())
            self._prompt(task, '是否支付'+label+'？', [dict(value=True,label='支付并执行'),dict(value=False,label='不支付')])
            return
        if op == 'reveal_draw':
            cards = self._draw(step.get('count', 1))
            self._log('%s公开牌库顶卡：%s。' % (p['name'], '、'.join(self.cards[c]['name'] for c in cards)),p)
            if 'keep_filter' in step:
                kept = [c for c in cards if self._card_filter(self.cards[c], step['keep_filter'])]
                p['hand'].extend(kept)
                remaining = Counter(cards)-Counter(kept)
                self.state['discard'].extend(remaining.elements())
            else:
                p['hand'].extend(cards)
            for card_id in cards:
                tags = self.cards[card_id].get('tags', [])
                if step.get('tag_potions'):
                    self._effects(p, {'pot':len(tags)} if tags else {'strength':1}, action)
                if step.get('tag_affection'):
                    self._effects(p, {'affection':1} if tags else {'strength':2}, action)
            return
        if op in ('reveal', 'peek', 'peek_publish'):
            if op == 'peek_publish':
                cell = self._cell(step['tile'])
                data = TILES[cell['loot']]
                self._prompt(task, '已查看 %s：%s，%s星。是否公开？' % (cell['id'],data['name'],data.get('star',0)),
                             [dict(value=True,label='公开给所有人',description='%s · %s星'%(data['name'],data.get('star',0)),preview=data['source']),dict(value=False,label='保持私密',preview=data['source'])])
            else:
                options = [self._board_option(c) for c in self.state['board'] if c['owner'] is None
                           and not c['revealed'] and not c.get('boss') and not self._tile_locked(c) and c['id'] not in context.get('seen', [])]
                self._prompt(task, '选择一块非首领迷宫' + ('公开' if op=='reveal' else '私下查看'), options,optional=step.get('optional',False))
            return
        if op in ('purify', 'replace', 'replace_hole', 'claim_replace', 'downgrade_base'):
            if step.get('variable') and not self.state.get('variable_supply'):
                self._log('变动板块供应已用完，跳过替换。',p)
                return
            options = []
            for c in self.state['board']:
                if op == 'downgrade_base':
                    eligible = c['owner'] == p['id'] and c['base'] and not c.get('lab')
                else:
                    eligible = c['owner'] is None and not c.get('boss') and not self._tile_locked(c)
                    if op == 'purify':
                        eligible = eligible and c['revealed'] and TILES[c['loot']].get('ishole')
                    if step.get('adjacent_own'):
                        eligible = eligible and any(n['owner']==p['id'] for n in self._neighbors(c))
                    if step.get('concealed'):
                        eligible = eligible and not c['revealed']
                    if step.get('region'):
                        eligible = eligible and self._region(c) == step['region']
                    if step.get('adjacent_base'):
                        eligible = eligible and any(n['owner']==p['id'] and n['base'] for n in self._neighbors(c))
                if eligible:
                    options.append(self._board_option(c))
            self._prompt(task, {'purify':'净化一个已公开的深渊洞穴', 'replace':'替换一个迷宫板块', 'replace_hole':'放置一个深渊洞穴',
                               'claim_replace':'获得一个迷宫并补充供应板块', 'downgrade_base':'将自己的据点降为冒险者'}[op], options, optional=step.get('optional',False))
            return
        if op == 'develop':
            names = {'gold':'金币 / 通常支付20金币','strength':'力量 / 通常支付3力量','pot':'秘药 / 通常支付2秘药','territory':'领地 / 通常控制3个地图格','cards':'事件 / 通常打出8张事件卡'}
            options = [dict(value=s,label=names[s]) for s in self.rules['development_slots'] if s not in p['developed'] and s not in step.get('exclude',[])]
            count = min(5-p['affection'],step.get('count',1))
            if count:
                self._prompt(task,'选择免费解锁的好感度条件',options,count,count)
            return
        if op == 'play':
            options = [self._card_option(c) for c in dict.fromkeys(p['hand']) if self._card_filter(self.cards[c],step.get('filter',{}))
                       and (self._requirements(p,{'tags':self.cards[c].get('requirements',{}).get('tags',{})},True) if step.get('ignore_non_tag_requirements') else self._requirements(p,self.cards[c].get('requirements',{}),True)) and self._can_nested_play(p,c,step)]
            self._prompt(task,'选择要打出的事件卡',options,optional=step.get('optional',False))
            return
        if op in ('play_payment', 'explore_payment'):
            if op == 'explore_payment' and not self._prepare_explore(p,task):
                return
            card = self.cards.get(step.get('card'),{})
            consume = 0 if step.get('ignore_extra') or op=='explore_payment' else card.get('consume_piece',0)
            if self._has_passive(p,'tile_potion_payment'):consume=max(0,consume-p['pot']) if p.get('prefer_pot') else min(consume,len(p['tiles']))
            maximum = len(p['tiles']) if op=='explore_payment' and self._has_passive(p,'tiles_as_strength') else consume
            self._prompt(task,'探索 / 翻开后支付' if op=='explore_payment' else '出牌 / 支付费用',
                         self._tile_options(p) if maximum else [],consume,maximum,mode='payment')
            return
        if op == 'build':
            options = []
            for cell in self.state['board']:
                if cell['owner'] != p['id'] or cell['base']:
                    continue
                if step.get('adjacent_base') and not any(n['base'] and n['owner']==p['id'] for n in self._neighbors(cell)):
                    continue
                cost = self.build_cost(p['id'],cell['id'])
                cost = max(0,cost-self.rules['build_cost']) if step.get('free') else cost
                if step.get('no_surcharge'):
                    cost = 0 if step.get('free') else self.rules['build_cost']
                if self._affordable(p,{'gold':cost}):
                    options.append(dict(self._board_option(cell),label='建设 / %s金币' % cost))
            self._prompt(task,'选择据点位置',options,optional=step.get('optional',True))
            return
        if op == 'explore':
            options = [self._board_option(c) for c in self.state['board'] if self.can_explore(p['id'],c['id'],allow_hole=step.get('hole_claim',False))]
            self._prompt(task,'选择探索目标',options,optional=step.get('optional',False))
            return
        if op == 'potion':
            from guild_potions import available
            options = [dict(value=k,label='%s · %s秘药' % (v['name'],v['cost'])) for k,v in POTIONS.items()
                       if available(self,p,k,bool(step.get('ignore_slot',False)))]
            self._prompt(task,'选择秘药行动',options)
            return
        if op == 'achievement':
            options = []
            for public, ids in ((False,p['achievements']),(True,self.state['public_achievements'])):
                for aid in ids:
                    card = ACHIEVEMENTS[aid]
                    if self._requirements(p,card.get('requirement',{})) and self._requirements(p,card.get('requirements',{})):
                        if self._affordable(p,{'gold':max(0,card['price']-step.get('discount',0))}):
                            options.append(dict(value=dict(id=aid,public=public),label=('公开 · ' if public else '私人 · ')+card['name'],image=card['source']))
            self._prompt(task,'立即完成一张王权',options,optional=True)
            return
        if op == 'lab_move':
            options = []
            occupied={(c['q'],c['r']) for c in self.state['board']}
            rim={(q+dq,r+dr) for q,r in occupied for dq,dr in ((1,0),(0,1),(-1,1),(-1,0),(0,-1),(1,-1))}-occupied
            for q,r in sorted(rim):
                options.append(dict(value=[q,r],label='地图外缘',board=True,q=q,r=r))
            self._prompt(task,'选择浮空实验室位置（地图外侧）',options)
            return
        if op == 'lab_recall':
            p['lab'], p['lab_ready'] = None, True
            return
        raise ValueError('Unknown effect step: %s' % op)

    def _execute_choice_step(self, p, task, values, extra):
        step, source, context = task['step'], task['source'], task['context']
        op = step['op']
        action = dict(_source=source, _context=context)
        if op in ('recall_tile', 'claim_blank_tile', 'build_region'):
            for value in values:
                c=self._cell(value)
                if op=='recall_tile':
                    c.update(owner=None,base=False,loot=step['replacement'],revealed=True,back_star=step['back_star']);p['available']+=1
                elif op=='claim_blank_tile':
                    self._take_loot(p,step['tile'],dict(no_miasma=True));c.update(owner=p['id'],base=False);p['available']-=1
                else:self._build(p,value,free=True,no_surcharge=True)
            return
        if op == 'attach_tile_bonus':
            t=p['tiles'].pop(values[0]);p['hero_tiles'].append(t);p['gold']+=step['gold'];p['pot']+=step['pot_per_point']*max(0,TILES[t].get('point',0))
            return
        if op == 'draw_keep':
            cards=task['step']['cards'];p['hand'].append(cards[values[0]])
            p['offered'] += [c for i,c in enumerate(cards) if i!=values[0]]
            return
        if op == 'play_facedown_discount':
            if values:
                found=self._source_card(dict(player=p['id'],uid=values[0]))
                if not found:raise ValueError('背面事件已失效。')
                owner,i,card,meta=found
                if not meta['face_down']:raise ValueError('只能翻开背面事件。')
                p['played'].pop(i);p['card_states'].pop(i);p['hand'].append(card['id'])
                self._enqueue(p,[dict(op='play_payment',card=card['id'],discount=step['discount'])],source)
            return
        if op == 'develop_with_civ_cost':
            self._pay(p,dict(gold=step['cost']+self.state['civ']))
            self._develop(p,1,dict(slots=values),free=True)
            found=self._source_card(source)
            if found:found[3]['adventurers']+=1;p['available']-=1
            self._effects(p,dict(civ=step['civ']),dict(_source=source))
            return
        if op == 'prologue_pick':
            if self.rules['options']['solo']:self._pay(p,{'gold':10*len(values)})
            p['prologue']=values;p['prologue_offered']=[]
            for i in values:
                d=PROLOGUES[i];self._gain_tags(p,d['tags']);self._effects(p,d['effect'])
                self._log('%s的故事开始：《%s》。'%(p['name'],d['name']),p)
            return
        if op in ('draw_select', 'story_library'):
            cards=step['cards'];p['hand']+=[c for i,c in enumerate(cards) if i in values]
            remaining=[c for i,c in enumerate(cards) if i not in values]
            if op=='story_library':
                for c in remaining:
                    p['played'].append(c);self._card_states(p)[-1]['face_down']=True;p['gold_pro']+=step['gold_pro_per']
            else:self.state['discard']+=remaining
            return
        if op == 'quest_pick':
            p['quest_offered']=[];self._enqueue(p,[dict(op='quest_place',card=values[0])])
            return
        if op == 'quest_place':
            self.state['quests'][values[0]]=dict(card=step['card'],done=False)
            self._log('%s发布委托《%s》。'%(p['name'],QUESTS[step['card']]['name']),p)
            return
        if op == 'festival_pick':
            slot=values[0];self.state['festival_slots'].remove(slot);p['festival_tokens']+=1
            if slot==0 and len(self.state['players'])>=3:self._enqueue(p,[dict(op='draw_select',count=4,keep=2)])
            elif slot==(1 if len(self.state['players'])>=3 else 0):self._enqueue(p,[dict(op='draw_select',count=3,keep=1)])
            return
        if op == 'scout_pay':
            payment=values[0];self._pay(p,{payment:3 if payment=='gold' else 1})
            self.state['scouts_used'].append(payment);self._enqueue(p,[dict(op='scout_target')])
            return
        if op == 'scout_target':
            cell=self._cell(values[0]);self.state['scouts'].append(dict(tile=cell['id'],owner=p['id']))
            if not cell['revealed']:
                p['private_tiles'][cell['id']]=cell['loot'];self._enqueue(p,[dict(op='peek_publish',tile=cell['id'])])
            return
        if op == 'dragon_move':
            self.state['dragon']['tile'] = values[0]
            return
        if op == 'dragon_pay':
            n=values[0];self._pay(p,dict(strength=n,gold=max(0,step['cost']-5*n)))
            dragon=self.state['dragon']
            if dragon['eggs']:
                dragon['eggs']-=1;p['dragon_points']+=2;dragon['tile']=dragon['home']
                self._enqueue(p,[dict(op='treasure')])
            else:dragon['active']=False;p['dragon_points']+=6
            self._log('%s成功讨伐潜行之龙。'%p['name'],p)
            return
        if op == 'clear_forest':
            self._cell(values[0])['forest']=False;p['festival_tokens']+=1
            return
        if op == 'discount_by_production':
            n=values[0]
            self._enqueue(p,[dict(op='play',discount=step['discount_per']*n,costs=dict(gold_pro=n))],source)
            return
        if op == 'refresh_actions':
            for value in values:
                if value=='hero':
                    p['used']=[u for u in p['used'] if u!='ability']
                else:
                    found=self._source_card(dict(player=p['id'],uid=value))
                    if found:
                        found[3]['used_round']=None
                        p['used']=[u for u in p['used'] if u!='card:%s'%found[2]['id']]
            return
        if op == 'draw_play_free':
            cards=step['cards'];selected=values[0]
            p['hand'].append(cards[selected])
            self.state['discard'] += [c for i,c in enumerate(cards) if i!=selected]
            self._play(p,dict(card=cards[selected],_ignore_extra=True,_ignore_requirements=True),free=True)
            return
        if op == 'draw_use_effect':
            cards=step['cards'];chosen=cards[values[0]]
            self.state['discard'] += list(cards)
            card=self.cards[chosen]
            action=dict(_source=source,_context=dict(origin='card',on_play=True))
            self._effects(p,{k:deepcopy(v) for k,v in card.items() if k not in ('costs','tags')},action)
            civ=self.state['civ']
            for rule in card.get('conditional',[]):
                if rule.get('civ_min',1)<=civ<=rule.get('civ_max',10**9) and self._requirements(p,rule.get('requirements',{})):
                    self._effects(p,rule.get('effect',{}),action)
            return
        if op in ('restore_cards', 'return_played', 'repeat_card'):
            for uid in values:
                found=self._source_card(dict(player=p['id'],uid=uid))
                if not found:continue
                owner,i,card,meta=found
                if op=='restore_cards':meta['face_down']=False;p['strength']+=step.get('strength_each',0)
                elif op=='return_played':
                    p['available']+=meta['adventurers']-int(p.get('special_attached')==meta['uid'])
                    if p.get('special_attached')==meta['uid']:p['special_attached']=None;p['special_adventurer']=True
                    p['hand'].append(p['played'].pop(i));p['card_states'].pop(i)
                else:self._enqueue(p,[dict(op='repeat_play',card=card['id'],civ=self.state['civ'])],dict(player=p['id'],uid=uid))
            return
        if op == 'attach_tile_to_hero':
            tile=p['tiles'].pop(values[0]);p['hero_tiles'].append(tile);p['gold']+=step['gold'];p['strength']+=step['strength_if_point']*int(TILES[tile].get('point',0)>0)
            return
        if op == 'consume_tiles' and (self._has_passive(p, 'tile_potion_payment')):
            real=[i for i in values if type(i) is int];pot=len(values)-len(real)
            if p['pot']<pot:raise ValueError('用于代替板块的秘药不足。')
            p['pot']-=pot
            tiles=[p['tiles'][i] for i in real]
            for i in sorted(real,reverse=True):p['tiles'].pop(i)
            self._pay(p,step.get('costs',{}))
            for tile in tiles:
                self._emit(p,'consume_tile',dict(tile=tile))
                if step.get('stars_gold'):
                    self._effects(p,dict(gold=TILES[tile].get('star',0)*step['stars_gold']),action)
                self._effects(p,step.get('per',{}),action)
                if 'scrap' in TILES[tile].get('tags',[]):
                    self._effects(p,step.get('scrap_bonus',{}),action)
                if TILES[tile].get('star',0) >= step.get('star_min',10**9):
                    self._effects(p,step.get('star_bonus',{}),action)
            self._effects(p,step.get('effect',{}),action)
            for _ in range(pot):self._effects(p,step.get('per',{}),dict(_source=source))
            return
        if op == 'sacrifice_tile_play':
            tile=p['tiles'].pop(values[0]);self._emit(p,'consume_tile',dict(tile=tile));self._pay(p,step['costs'])
            self._enqueue(p,[dict(op='play',free=True,filter=dict(price_max=step['price_max']))],source)
            return
        if op == 'build_tag_discount':
            p['_build_discount']=min(step['max_discount'],step['discount_per']*self._tags(p)[step['tag']])
            try:self._build(p,values[0])
            finally:p.pop('_build_discount',None)
            return
        if op in ('swap_tiles', 'explore_swap'):
            if values:
                a=step['payment']['step']['tile'] if op=='explore_swap' else values[1]
                self._swap(self._cell(a),self._cell(values[0]))
            if op=='explore_swap':self.state['effects'].insert(0,step['payment'])
            return
        if op == 'attach_adventurer' and (p.get('special_adventurer')):
            found=self._source_card(source)
            if found and not found[3]['face_down']:
                p['available']-=values[0]-1;p['special_adventurer']=False;p['special_attached']=found[3]['uid'];found[3]['adventurers']+=values[0]
                self._effects(p,step.get('effect',{}),dict(_source=source))
            return
        if op == 'branch':
            self._effects(p,step['options'][values[0]]['effect'],action)
            return
        if op == 'pay_resource':
            self._pay(p,{step['resource']:values[0]})
            for _ in range(values[0]):
                self._effects(p,step.get('per',{}),action)
            return
        if op == 'draw_achievement_select':
            p['achievements'].extend(values)
            # Unselected unused cards return to the bottom of the unused deck.
            self.state['achievement_deck'][:0] = [k for k in step['drawn'] if k not in values]
            return
        if op == 'treasure':
            key = values[0]
            self.state['treasure_pool'].remove(key)
            p['treasures'].append(key)
            self._effects(p,self.rules['treasures'][key],action)
            self._log('%s开启宝箱，获得%s：%s。' % (p['name'],self.rules['treasures'][key]['name'],self._treasure_reward(key)),p)
            return
        if op == 'flip':
            for uid in values:
                self._flip(dict(player=p['id'],uid=uid))
                self._effects(p,step.get('per',{}),action)
            return
        if op in ('discard_draw', 'discard_gain', 'play_facedown'):
            cards = [p['hand'][i] for i in values]
            for i in sorted(values,reverse=True):
                p['hand'].pop(i)
            if op == 'play_facedown':
                for card in cards:
                    p['played'].append(card)
                    self._card_states(p)[-1]['face_down'] = True
                self._effects(p,step.get('effect',{}),action)
            else:
                self.state['discard'].extend(c for c in cards if not self.cards[c].get('special'))
                if op == 'discard_draw':
                    p['hand'].extend(self._draw(len(cards)+step.get('bonus',0)))
                elif step.get('resource'):
                    self._effects(p,{step['resource']:len(cards)*step.get('per',1)},action)
                self._effects(p,step.get('effect',{}),action)
            return
        if op == 'attach_adventurer':
            found = self._source_card(source)
            if found and not found[3]['face_down']:
                p['available'] -= values[0]
                found[3]['adventurers'] += values[0]
                self._effects(p,step.get('effect',{}),action)
            return
        if op in ('consume_tiles', 'attach_tile'):
            tiles = [p['tiles'][i] for i in values]
            for i in sorted(values,reverse=True):
                p['tiles'].pop(i)
            # Reserve selected tiles before Horn substitutes other tiles for potions.
            # Engine.apply rolls back the entire choice if the remaining cost fails.
            self._pay(p,step.get('costs',{}))
            if op == 'attach_tile':
                found = self._source_card(source)
                if not found or found[3]['face_down']:
                    raise ValueError('附着目标已经失效。')
                found[3]['tiles'].extend(tiles)
                for tile in tiles:
                    self._effects(p,step.get('per',{}),action)
            else:
                for tile in tiles:
                    self._emit(p,'consume_tile',dict(tile=tile))
                    if step.get('stars_gold'):
                        self._effects(p,dict(gold=TILES[tile].get('star',0)*step['stars_gold']),action)
                    self._effects(p,step.get('per',{}),action)
                    if 'scrap' in TILES[tile].get('tags',[]):
                        self._effects(p,step.get('scrap_bonus',{}),action)
                    if TILES[tile].get('star',0) >= step.get('star_min',10**9):
                        self._effects(p,step.get('star_bonus',{}),action)
            self._effects(p,step.get('effect',{}),action)
            return
        if op == 'pay_effect':
            if values[0]:
                costs = dict(step.get('costs',{}))
                if step.get('can_trans') and costs.get('gold',0) > p['gold']:
                    needed = (costs['gold']-p['gold']+4)//5
                    costs['strength'] = costs.get('strength',0)+needed
                    costs['gold'] = max(0,costs['gold']-5*needed)
                self._pay(p,costs)
                self._effects(p,step.get('effect',{}),action)
            else:
                self._effects(p,step.get('otherwise',{}),action)
            return
        if op in ('reveal', 'peek'):
            cell = self._cell(values[0])
            seen = context.get('seen',[]) + [cell['id']]
            next_context = dict(context,seen=seen)
            sequence = []
            if op == 'reveal':
                cell['revealed'] = True
                self._emit(p,'reveal',dict(hole=bool(TILES[cell['loot']].get('ishole'))))
            else:
                p['private_tiles'][cell['id']] = cell['loot']
                sequence.append(dict(op='peek_publish',tile=cell['id']))
            if step.get('count',1) > 1:
                sequence.append(dict(step,count=step['count']-1))
            self._enqueue(p,sequence,source,next_context)
            if op == 'reveal':
                self._dragon_toward(p, values[0])
            return
        if op == 'peek_publish':
            if values[0]:
                cell = self._cell(step['tile'])
                cell['revealed'] = True
                self._emit(p,'reveal',dict(hole=bool(TILES[cell['loot']].get('ishole'))))
                self._dragon_toward(p, step['tile'])
            return
        if op in ('purify', 'replace', 'replace_hole', 'claim_replace', 'downgrade_base'):
            cell = self._cell(values[0])
            if op == 'downgrade_base':
                cell['base'] = False
                self._effects(p,step.get('effect',{}),action)
                return
            previous = cell['loot']
            if op in ('purify','claim_replace'):
                self._take_loot(p,previous,dict(action,no_miasma=not step.get('reduce_miasma',False)))
                if TILES[previous].get('ishole'):
                    self._effects(p,step.get('hole_bonus',{}),action)
                if step.get('variable_flip') and TILES[previous].get('variable'):
                    self._flip(source)
            replacement = 'tile14' if op=='replace_hole' else step.get('tile','tile21')
            if step.get('variable'):
                choices = [k for k,t in TILES.items() if t.get('variable')]
                if not choices:
                    raise ValueError('缺少变动迷宫供应数据。')
                replacement = self._draw_variable()
            cell.update(loot=replacement,revealed=replacement in ('tile14','tile21'),back_star=2 if TILES[replacement].get('variable') else 1)
            for other in self.state['players']:
                other['private_tiles'].pop(cell['id'],None)
            return
        if op == 'develop':
            self._develop(p,len(values),dict(action,slots=values),free=True)
            return
        if op == 'play':
            self._enqueue(p,[dict(step,op='play_payment',card=values[0])],source,context)
            return
        if op == 'explore':
            step = dict(step, op='explore_payment', tile=values[0])
            step['discount'] = step.get('discount', 0) + p.pop('next_explore_discount', 0)
            self._enqueue(p,[step],source,context)
            return
        if op in ('play_payment', 'explore_payment'):
            if not isinstance(extra,dict):
                raise ValueError('费用参数无效。')
            strength, pot = extra.get('strength',0), extra.get('pot',0)
            if type(strength) is not int or type(pot) is not int or strength < 0 or pot < 0:
                raise ValueError('支付数量必须是非负整数。')
            pieces = [p['tiles'][i] for i in values]
            if op == 'play_payment':
                self._play(p,dict(action,card=step['card'],strength=strength,pieces=pieces,
                           _discount=self._nested_discount(p,step),_ignore_extra=step.get('ignore_extra',False),
                           _ability_costs=step.get('costs',{}),_ignore_non_tag_requirements=step.get('ignore_non_tag_requirements',False)),free=step.get('free',False))
                self._effects(p,step.get('on_success',{}),action)
            else:
                outcome = self._explore(p,dict(action,tile=step['tile'],strength=strength,pieces=pieces,pot=pot,
                                       flash=extra.get('flash',False),lab=extra.get('lab',False),hole_claim=step.get('hole_claim',False),
                                       _discount=step.get('discount',0),_potion_strength=step.get('potion_strength',0)))
                if self.state.get('last_action'):
                    self.state['last_action']['outcome'] = outcome
                if outcome == 'explored':
                    self._effects(p,step.get('on_success',{}),action)
                elif outcome == 'hole' and step.get('hole_extra',True):
                    p['extra_actions'] += 1
            return
        if op == 'build':
            self._build(p,values[0],free=step.get('free',False),no_surcharge=step.get('no_surcharge',False))
            if step.get('reveal_neighbors'):
                for cell in self._neighbors(self._cell(values[0])):
                    if cell['owner'] is None and not cell['q']==cell['r']==0:
                        cell['revealed'] = True
            return
        if op == 'potion':
            self._potion(p,dict(action,option=values[0],_ignore_slot=step.get('ignore_slot',False),_preserve_slot=step.get('preserve_slot',False)))
            return
        if op == 'achievement':
            self._achievement(p,values[0],discount=step.get('discount',0))
            return
        if op == 'lab_move':
            p['lab'] = dict(q=values[0][0],r=values[0][1])
            return
        raise ValueError('Unknown effect choice: %s' % op)
