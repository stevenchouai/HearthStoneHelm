extern alias simulator;
#nullable enable

using System.Text;
using System.Text.Json;
using SabberStoneCore.Enums;
using SabberStoneCore.Model;
using SabberStoneCore.Model.Entities;
using SabberStoneCore.Tasks.PlayerTasks;
using GameRecord = simulator::HsSim.GameRecord;
using Simulation = simulator::HsSim.Simulation;

internal static class HpcSimHostProgram
{
    private static readonly JsonSerializerOptions JsonOpts = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
        WriteIndented = false,
    };

    private static readonly Dictionary<string, string> StandardDeckCodes = new(StringComparer.Ordinal);
    private static ExperimentMeta _meta = null!;
    private static Game? _game;
    private static List<PlayerTask> _legal = new();
    private static int _agentSeat = 1;
    private static string _opponentPolicy = "heuristic";
    private static string _deck1Name = "";
    private static string _deck2Name = "";
    private static string _deck1Code = "";
    private static string _deck2Code = "";
    private static int _seed = 42;
    private static int _stepCount = 0;
    private static string _matchId = "";
    private static Random _oppRng = new(42);

    private static int Main(string[] args)
    {
        Console.InputEncoding = new UTF8Encoding(false);
        Console.OutputEncoding = new UTF8Encoding(false);

        var policy = OfflinePoolPolicy.Load();
        string metaId = policy.Metas.Any(m => m.Id == "black-empire") ? "black-empire" : policy.ActiveMetaId;
        string? decksJsonPath = null;
        for (int i = 0; i < args.Length; i++)
        {
            if (args[i] == "--meta" && i + 1 < args.Length) metaId = args[++i];
            else if (args[i] == "--decks-json" && i + 1 < args.Length) decksJsonPath = args[++i];
        }

        _meta = ExperimentMeta.Load(metaId);
        LoadStandardDecks(decksJsonPath);

        WriteLine(new
        {
            status = "ready",
            engine = "fasterstone-net10",
            meta_id = _meta.Id,
            builtin_decks = StandardDeckCodes.Keys.OrderBy(x => x, StringComparer.Ordinal).ToArray(),
        });

        string? line;
        while ((line = Console.ReadLine()) != null)
        {
            line = line.Trim().TrimStart('\ufeff');
            if (line.Length == 0) continue;

            string reqId = "";
            try
            {
                using var doc = JsonDocument.Parse(line);
                var root = doc.RootElement;
                if (root.TryGetProperty("id", out var idEl)) reqId = idEl.GetString() ?? "";
                string op = root.TryGetProperty("op", out var opEl) ? (opEl.GetString() ?? "").ToLowerInvariant() : "";

                if (op == "ping")
                {
                    WriteLine(new { id = reqId, ok = true, pong = true, engine = "fasterstone-net10" });
                }
                else if (op == "list_decks")
                {
                    WriteLine(new { id = reqId, ok = true, decks = StandardDeckCodes });
                }
                else if (op == "reset")
                {
                    HandleReset(reqId, root);
                }
                else if (op == "step")
                {
                    HandleStep(reqId, root);
                }
                else if (op == "shutdown")
                {
                    WriteLine(new { id = reqId, ok = true });
                    break;
                }
                else
                {
                    WriteLine(new { id = reqId, ok = false, error = $"Unknown op: {op}" });
                }
            }
            catch (Exception ex)
            {
                WriteLine(new { id = reqId, ok = false, error = $"{ex.GetType().Name}: {ex.Message}" });
            }
        }
        return 0;
    }

    private static void LoadStandardDecks(string? explicitPath)
    {
        var candidates = new List<string>();
        if (!string.IsNullOrWhiteSpace(explicitPath)) candidates.Add(explicitPath);
        string? envPilot = Environment.GetEnvironmentVariable("HPC_PILOT_DIR");
        if (!string.IsNullOrWhiteSpace(envPilot))
            candidates.Add(Path.Combine(envPilot, "exp", "standard-decks.json"));

        string dir = AppContext.BaseDirectory;
        for (int i = 0; i < 8 && !string.IsNullOrEmpty(dir); i++)
        {
            candidates.Add(Path.Combine(dir, "HearthPilot", "exp", "standard-decks.json"));
            dir = Path.GetDirectoryName(dir) ?? "";
        }

        foreach (string path in candidates)
        {
            if (File.Exists(path))
            {
                var parsed = JsonSerializer.Deserialize<Dictionary<string, string>>(File.ReadAllText(path));
                if (parsed != null)
                {
                    foreach (var kv in parsed) StandardDeckCodes[kv.Key] = kv.Value;
                }
                break;
            }
        }
    }

    private static (ImportedDeck Deck, string Name, string Code) ResolveDeck(string input, string label)
    {
        string raw = (input ?? "").Trim();
        if (string.IsNullOrEmpty(raw))
        {
            if (StandardDeckCodes.Count > 0)
            {
                var first = StandardDeckCodes.First();
                raw = first.Value;
                var d = ImportedDeck.Parse(label, raw, _meta);
                return (d, first.Key, raw);
            }
            throw new ArgumentException($"{label}: deck is empty and no standard-decks.json found.");
        }
        if (StandardDeckCodes.TryGetValue(raw, out string? mapped))
        {
            var d = ImportedDeck.Parse(label, mapped, _meta);
            return (d, raw, mapped);
        }
        var parsed = ImportedDeck.Parse(label, raw, _meta);
        return (parsed, string.IsNullOrWhiteSpace(parsed.Name) ? label : parsed.Name, raw);
    }

    private static void HandleReset(string reqId, JsonElement root)
    {
        string d1In = root.TryGetProperty("deck1", out var d1El) ? (d1El.GetString() ?? "") : "";
        string d2In = root.TryGetProperty("deck2", out var d2El) ? (d2El.GetString() ?? "") : "";
        _seed = root.TryGetProperty("seed", out var sEl) && sEl.TryGetInt32(out int s) ? s : 42;
        _agentSeat = root.TryGetProperty("agent_seat", out var aEl) && aEl.TryGetInt32(out int a) && a is 1 or 2 ? a : 1;
        _opponentPolicy = root.TryGetProperty("opponent_policy", out var pEl) ? (pEl.GetString() ?? "heuristic").ToLowerInvariant() : "heuristic";

        var r1 = ResolveDeck(d1In, "deck1");
        var r2 = string.IsNullOrWhiteSpace(d2In) ? r1 : ResolveDeck(d2In, "deck2");
        if (r1.Deck.Format != r2.Deck.Format)
            throw new ArgumentException($"Deck formats differ: {r1.Deck.Format} vs {r2.Deck.Format}");

        _deck1Name = r1.Name;
        _deck2Name = r2.Name;
        _deck1Code = r1.Code;
        _deck2Code = r2.Code;
        _stepCount = 0;
        _oppRng = new Random(_seed ^ 0x51A7);
        _matchId = $"sim-{_seed}-{r1.Name}-vs-{r2.Name}";
        _game = ImportedDeck.CreateGame(r1.Deck, r2.Deck, _seed, _meta);

        AdvanceToNextDecision();
        EmitStateResponse(reqId, isReset: true);
    }

    private static void HandleStep(string reqId, JsonElement root)
    {
        if (_game == null)
            throw new InvalidOperationException("Environment not reset yet.");
        if (_game.State == State.COMPLETE)
        {
            EmitStateResponse(reqId, isReset: false);
            return;
        }

        if (_legal.Count == 0)
            _legal = Simulation.Legal(_game);

        PlayerTask? chosen = null;
        if (root.TryGetProperty("action_index", out var idxEl) && idxEl.TryGetInt32(out int idx))
        {
            if (idx < 0 || idx >= _legal.Count)
                throw new ArgumentOutOfRangeException(nameof(idx), $"action_index={idx} out of range [0, {_legal.Count})");
            chosen = _legal[idx];
        }
        else if (root.TryGetProperty("action", out var actEl) && actEl.ValueKind == JsonValueKind.Object)
        {
            chosen = MatchActionToLegalTask(actEl, _legal);
        }

        if (chosen == null)
            throw new ArgumentException("Could not resolve requested action against current FasterStone legal tasks.");

        Simulation.Process(_game, chosen);
        _stepCount++;

        AdvanceToNextDecision();
        EmitStateResponse(reqId, isReset: false);
    }

    private static void AdvanceToNextDecision()
    {
        if (_game == null) return;
        int guard = 0;
        while (_game.State != State.COMPLETE && guard++ < 4000 && _stepCount < 15000 && _game.Turn <= 160)
        {
            _legal = Simulation.Legal(_game);
            if (_legal.Count == 0) break;

            int activeSeat = _legal[0].Controller.PlayerId;
            if (_opponentPolicy == "external" || activeSeat == _agentSeat)
                return;

            PlayerTask oppTask = PickOpponentTask(_game, _legal, _opponentPolicy);
            Simulation.Process(_game, oppTask);
            _stepCount++;
        }
        _legal = _game.State == State.COMPLETE ? new List<PlayerTask>() : Simulation.Legal(_game);
    }

    private static PlayerTask PickOpponentTask(Game game, List<PlayerTask> legal, string policy)
    {
        if (legal.Count == 1) return legal[0];
        if (game.Step == Step.BEGIN_MULLIGAN)
        {
            // Keep cards with cost <= 3
            var actor = legal[0].Controller;
            var toReplace = actor.Choice?.Choices
                .Select(id => game.IdEntityDic.TryGetValue(id, out var ent) ? ent : null)
                .Where(ent => ent != null && ent.Cost > 3 && ent.Card.Id != "GAME_005")
                .Select(ent => ent!.Id)
                .ToHashSet() ?? new HashSet<int>();
            var exact = legal.OfType<ChooseTask>().FirstOrDefault(ct => ct.Choices.ToHashSet().SetEquals(toReplace));
            if (exact != null) return exact;
            return legal.OfType<ChooseTask>().FirstOrDefault(ct => ct.Choices.Count == 0) ?? legal[0];
        }
        if (policy == "random")
        {
            var nonConcede = legal.Where(t => t.PlayerTaskType != PlayerTaskType.CONCEDE).ToList();
            return nonConcede.Count > 0 ? nonConcede[_oppRng.Next(nonConcede.Count)] : legal[0];
        }

        // Fast built-in heuristic opponent: lethal/attack -> play highest-cost card -> activate -> hero power -> end turn
        PlayerTask best = legal[0];
        double bestScore = -1e9;
        foreach (var t in legal)
        {
            double sc = t.PlayerTaskType switch
            {
                PlayerTaskType.CONCEDE => -1000.0,
                PlayerTaskType.END_TURN => 0.0,
                PlayerTaskType.CHOOSE => 10.0,
                PlayerTaskType.MINION_ATTACK or PlayerTaskType.HERO_ATTACK =>
                    t.ActionTarget is Hero ? 25.0 + Tag(t.Source, GameTag.ATK) * 2.0 : 20.0 + Tag(t.ActionTarget, GameTag.ATK) * 1.5,
                PlayerTaskType.PLAY_CARD => 15.0 + (t.Source?.Cost ?? 0) * 2.0,
                PlayerTaskType.ACTIVATE_LOCATION or PlayerTaskType.ACTIVATE_OLD_GOD => 14.0,
                PlayerTaskType.HERO_POWER => 8.0,
                PlayerTaskType.TRADE_CARD or PlayerTaskType.PREPARE_CARD => 4.0,
                _ => 1.0,
            };
            if (sc > bestScore)
            {
                bestScore = sc;
                best = t;
            }
        }
        return best;
    }

    private static PlayerTask? MatchActionToLegalTask(JsonElement actEl, List<PlayerTask> legal)
    {
        string type = actEl.TryGetProperty("type", out var tEl) ? (tEl.GetString() ?? "").ToUpperInvariant() : "";
        if (type == "END_TURN")
            return legal.FirstOrDefault(t => t.PlayerTaskType == PlayerTaskType.END_TURN) ?? legal.LastOrDefault();
        if (type == "CONCEDE")
        {
            var c = legal.FirstOrDefault(t => t.PlayerTaskType == PlayerTaskType.CONCEDE);
            if (c != null) return c;
            if (_game != null)
            {
                var actor = legal.Count > 0 ? legal[0].Controller : _game.CurrentPlayer;
                return ConcedeTask.Any(actor);
            }
        }
        if (type == "KEEP_MULLIGAN")
        {
            var actor = legal[0].Controller;
            var hand = actor.HandZone.ToList();
            HashSet<int>? replaceIds = null;
            if (actEl.TryGetProperty("replace_slots", out var repEl) && repEl.ValueKind == JsonValueKind.Array)
            {
                replaceIds = new HashSet<int>();
                foreach (var s in repEl.EnumerateArray())
                {
                    int slot = s.GetInt32();
                    if (slot >= 0 && slot < hand.Count) replaceIds.Add(hand[slot].Id);
                }
            }
            else if (actEl.TryGetProperty("keep_slots", out var keepEl) && keepEl.ValueKind == JsonValueKind.Array)
            {
                var keepSet = new HashSet<int>();
                foreach (var s in keepEl.EnumerateArray()) keepSet.Add(s.GetInt32());
                replaceIds = new HashSet<int>();
                for (int i = 0; i < hand.Count; i++)
                    if (!keepSet.Contains(i) && hand[i].Card.Id != "GAME_005") replaceIds.Add(hand[i].Id);
            }
            if (replaceIds != null)
            {
                var exact = legal.OfType<ChooseTask>().FirstOrDefault(ct => ct.Choices.ToHashSet().SetEquals(replaceIds));
                if (exact != null) return exact;
            }
            return legal.OfType<ChooseTask>().FirstOrDefault(ct => ct.Choices.Count == 0) ?? legal[0];
        }
        if (type == "CHOOSE_OPTION")
        {
            int cslot = actEl.TryGetProperty("choice_slot", out var csEl) && csEl.ValueKind == JsonValueKind.Number ? csEl.GetInt32() : 0;
            var chooses = legal.OfType<ChooseTask>().ToList();
            if (cslot >= 0 && cslot < chooses.Count) return chooses[cslot];
            return chooses.FirstOrDefault();
        }

        int? srcEid = TryNestedInt(actEl, "source", "entity_id");
        int? srcSlot = TryNestedInt(actEl, "source", "slot");
        int? tgtEid = TryNestedInt(actEl, "target", "entity_id");
        string tgtZone = TryNestedStr(actEl, "target", "zone");
        int? tgtSlot = TryNestedInt(actEl, "target", "slot");
        int? boardPos = actEl.TryGetProperty("board_position", out var bpEl) && bpEl.ValueKind == JsonValueKind.Number ? bpEl.GetInt32() : null;

        IEnumerable<PlayerTask> pool = type switch
        {
            "PLAY_CARD" => legal.Where(t => t.PlayerTaskType == PlayerTaskType.PLAY_CARD),
            "ATTACK" => legal.Where(t => t.PlayerTaskType is PlayerTaskType.MINION_ATTACK or PlayerTaskType.HERO_ATTACK),
            "USE_HERO_POWER" => legal.Where(t => t.PlayerTaskType == PlayerTaskType.HERO_POWER),
            "ACTIVATE_OBJECT" => legal.Where(t => t.PlayerTaskType is PlayerTaskType.ACTIVATE_LOCATION or PlayerTaskType.ACTIVATE_OLD_GOD),
            "TRADE_CARD" => legal.Where(t => t.PlayerTaskType == PlayerTaskType.TRADE_CARD),
            "PREPARE_CARD" => legal.Where(t => t.PlayerTaskType == PlayerTaskType.PREPARE_CARD),
            _ => legal,
        };

        PlayerTask? best = null;
        int bestScore = -1;
        foreach (var t in pool)
        {
            int sc = 0;
            if (srcEid.HasValue && t.Source != null && t.Source.Id == srcEid.Value) sc += 100;
            else if (srcSlot.HasValue && t.Source != null && SlotOf(t.Source) == srcSlot.Value) sc += 50;

            if (tgtEid.HasValue)
            {
                if (t.ActionTarget != null && t.ActionTarget.Id == tgtEid.Value) sc += 100;
                else continue;
            }
            else if (!string.IsNullOrEmpty(tgtZone))
            {
                if (t.ActionTarget == null) continue;
                string z = ZoneNameOf(t.ActionTarget, t.Controller);
                if (z != tgtZone) continue;
                sc += 40;
                if (tgtSlot.HasValue && SlotOf(t.ActionTarget) == tgtSlot.Value) sc += 30;
            }
            else if (t.ActionTarget == null)
            {
                sc += 10;
            }

            if (boardPos.HasValue && t is PlayCardTask pct && pct.ZonePosition == boardPos.Value)
                sc += 10;

            if (sc > bestScore)
            {
                bestScore = sc;
                best = t;
            }
        }
        return best;
    }

    private static void EmitStateResponse(string reqId, bool isReset)
    {
        var game = _game!;
        bool done = game.State == State.COMPLETE || _legal.Count == 0;
        int winner = 0;
        if (game.Player1.PlayState == PlayState.WON) winner = 1;
        else if (game.Player2.PlayState == PlayState.WON) winner = 2;

        double reward = 0.0;
        if (done && winner != 0)
            reward = winner == _agentSeat ? 1.0 : -1.0;

        int viewSeat = done ? _agentSeat : (_opponentPolicy == "external" ? _legal[0].Controller.PlayerId : _agentSeat);
        var obs = BuildObservation(game, viewSeat, _legal, done);

        var info = new
        {
            engine = "fasterstone-net10",
            meta_id = _meta.Id,
            seed = _seed,
            turn = game.Turn,
            step = _stepCount,
            winner,
            active_seat = done ? 0 : _legal[0].Controller.PlayerId,
            agent_seat = _agentSeat,
            deck1_name = _deck1Name,
            deck2_name = _deck2Name,
            legal_count = _legal.Count,
        };

        if (isReset)
            WriteLine(new { id = reqId, ok = true, obs, info });
        else
            WriteLine(new { id = reqId, ok = true, obs, reward, done, info });
    }

    private static object BuildObservation(Game game, int seat, List<PlayerTask> legal, bool done)
    {
        Controller me = seat == 1 ? game.Player1 : game.Player2;
        Controller opp = seat == 1 ? game.Player2 : game.Player1;

        string phase = "MAIN_ACTION";
        string? choiceKind = null;
        var choiceOptions = new List<object>();

        if (done)
        {
            phase = "GAME_OVER";
        }
        else if (game.Step == Step.BEGIN_MULLIGAN)
        {
            phase = "MULLIGAN";
            choiceKind = "MULLIGAN";
        }
        else if (legal.Count > 0 && legal.All(t => t.PlayerTaskType == PlayerTaskType.CHOOSE))
        {
            phase = "CHOICE";
            choiceKind = "DISCOVER";
            int idx = 0;
            foreach (var ct in legal.OfType<ChooseTask>())
            {
                int optId = ct.Choices.FirstOrDefault();
                IEntity? ent = optId > 0 && game.IdEntityDic.TryGetValue(optId, out var e) ? e : null;
                choiceOptions.Add(new
                {
                    slot = idx++,
                    entity_id = optId > 0 ? (int?)optId : null,
                    card_id = ent?.Card?.Id ?? "",
                    name_zh = ent?.Card?.Name ?? "",
                    card_text_zh = "",
                });
            }
        }

        var canAttackIds = new HashSet<int>(
            legal.Where(t => t.PlayerTaskType is PlayerTaskType.MINION_ATTACK or PlayerTaskType.HERO_ATTACK && t.Source != null)
                 .Select(t => t.Source!.Id)
        );
        var canFaceIds = new HashSet<int>(
            legal.Where(t => t.PlayerTaskType is PlayerTaskType.MINION_ATTACK or PlayerTaskType.HERO_ATTACK && t.Source != null && t.ActionTarget is Hero)
                 .Select(t => t.Source!.Id)
        );
        var canUseIds = new HashSet<int>(
            legal.Where(t => t.PlayerTaskType is PlayerTaskType.PLAY_CARD or PlayerTaskType.HERO_POWER or PlayerTaskType.ACTIVATE_LOCATION or PlayerTaskType.ACTIVATE_OLD_GOD && t.Source != null)
                 .Select(t => t.Source!.Id)
        );

        var legalDtos = legal.Select((t, idx) => SerializeAction(t, me, idx)).ToArray();

        return new
        {
            schema_version = "1.0",
            match_id = _matchId,
            log_revision = _stepCount,
            game_format = game.FormatType == FormatType.FT_WILD ? "WILD" : "STANDARD",
            phase,
            turn = game.Turn,
            is_my_turn = !done && (legal.Count == 0 || legal[0].Controller.PlayerId == seat),
            is_first_player = seat == 1,
            rope_remaining_sec = (double?)null,
            rope_burning = false,
            deck_name = seat == 1 ? _deck1Name : _deck2Name,
            deck_code = seat == 1 ? _deck1Code : _deck2Code,
            me = SerializeSide(me, isOwn: true, canAttackIds, canFaceIds, canUseIds),
            opponent = SerializeSide(opp, isOwn: false, canAttackIds, canFaceIds, canUseIds),
            choice_kind = choiceKind,
            choice_options = choiceOptions,
            events = Array.Empty<object>(),
            legal_actions = legalDtos,
            metadata = new { engine = "fasterstone-net10", meta_id = _meta.Id, active_seat = seat },
        };
    }

    private static object SerializeSide(
        Controller side,
        bool isOwn,
        HashSet<int> canAttackIds,
        HashSet<int> canFaceIds,
        HashSet<int> canUseIds)
    {
        var hero = side.Hero;
        var heroPower = hero?.HeroPower;
        var weapon = hero?.Weapon;

        var handList = isOwn
            ? side.HandZone.Select((c, idx) => SerializeEntity(c, idx, canAttackIds, canFaceIds, canUseIds)).ToArray()
            : Array.Empty<object>();
        var boardList = side.BoardZone.Select((b, idx) => SerializeEntity(b, idx, canAttackIds, canFaceIds, canUseIds)).ToArray();

        var knownDeck = new Dictionary<string, int>(StringComparer.Ordinal);
        if (isOwn)
        {
            foreach (var c in side.DeckZone)
            {
                string cid = c.Card?.Id ?? "";
                if (cid.Length > 0)
                    knownDeck[cid] = knownDeck.GetValueOrDefault(cid) + 1;
            }
        }

        return new
        {
            player_id = side.PlayerId,
            hero_class = hero?.Card?.Class.ToString() ?? "UNKNOWN",
            hero = hero != null ? SerializeEntity(hero, 0, canAttackIds, canFaceIds, canUseIds) : new { slot = 0, card_type = "HERO", health = 30, max_health = 30 },
            hero_power = heroPower != null ? SerializeEntity(heroPower, 0, canAttackIds, canFaceIds, canUseIds) : null,
            weapon = weapon != null ? SerializeEntity(weapon, 0, canAttackIds, canFaceIds, canUseIds) : null,
            mana = side.RemainingMana,
            max_mana = side.BaseMana,
            overload_locked = Tag(side, GameTag.OVERLOAD_LOCKED),
            overload_next = Tag(side, GameTag.OVERLOAD_OWED),
            hand = handList,
            hand_count = side.HandZone.Count,
            board = boardList,
            deck_count = side.DeckZone.Count,
            known_deck_cards = knownDeck,
            secret_count = side.SecretZone.Count,
            secrets = isOwn ? side.SecretZone.Select(s => s.Card?.Id ?? "").ToArray() : Array.Empty<string>(),
            corpses = Tag(side, GameTag.CORPSES),
            fatigue = Tag(side, GameTag.FATIGUE),
        };
    }

    private static object SerializeEntity(
        IEntity e,
        int slot,
        HashSet<int> canAttackIds,
        HashSet<int> canFaceIds,
        HashSet<int> canUseIds)
    {
        var ct = e.Card?.Type ?? CardType.INVALID;
        string ctype = ct switch
        {
            CardType.MINION => "MINION",
            CardType.SPELL => "SPELL",
            CardType.WEAPON => "WEAPON",
            CardType.LOCATION => "LOCATION",
            CardType.HERO => "HERO",
            CardType.HERO_POWER => "HERO_POWER",
            _ => "UNKNOWN",
        };
        int maxHp = ct == CardType.WEAPON ? Tag(e, GameTag.DURABILITY) : Tag(e, GameTag.HEALTH);
        int dmg = Tag(e, GameTag.DAMAGE);
        int hp = Math.Max(0, maxHp - dmg);
        bool canAtk = canAttackIds.Contains(e.Id);
        bool rushOnly = canAtk && !canFaceIds.Contains(e.Id);

        return new
        {
            slot,
            entity_id = e.Id,
            card_id = e.Card?.Id ?? "",
            name_zh = e.Card?.Name ?? "",
            card_type = ctype,
            cost = e is IPlayable p ? p.Cost : Tag(e, GameTag.COST),
            atk = Tag(e, GameTag.ATK),
            health = hp,
            max_health = maxHp,
            armor = Tag(e, GameTag.ARMOR),
            can_attack = canAtk,
            can_use = canUseIds.Contains(e.Id),
            rush_only = rushOnly,
            taunt = Tag(e, GameTag.TAUNT) > 0,
            divine_shield = Tag(e, GameTag.DIVINE_SHIELD) > 0,
            stealth = Tag(e, GameTag.STEALTH) > 0,
            immune = Tag(e, GameTag.IMMUNE) > 0,
            frozen = Tag(e, GameTag.FROZEN) > 0,
            poisonous = Tag(e, GameTag.POISONOUS) > 0,
            lifesteal = Tag(e, GameTag.LIFESTEAL) > 0,
            windfury = Tag(e, GameTag.WINDFURY) > 0,
            reborn = Tag(e, GameTag.REBORN) > 0,
            deathrattle = Tag(e, GameTag.DEATHRATTLE) > 0,
            spell_power = Tag(e, GameTag.SPELLPOWER),
            tradeable = Tag(e, GameTag.TRADEABLE) > 0,
            forgeable = OptionalTag(e, "FORGE") > 0,
            prepareable = false,
            dormant = Tag(e, GameTag.DORMANT),
            cooldown = OptionalTag(e, "LOCATION_ACTION_COOLDOWN"),
            is_coin = (e.Card?.Id ?? "") == "GAME_005",
            is_location = ct == CardType.LOCATION,
            is_titan = OptionalTag(e, "TITAN") > 0,
            card_text_zh = "",
            attached_ids = Array.Empty<string>(),
            raw_tags = new Dictionary<string, int>(),
        };
    }

    private static object SerializeAction(PlayerTask task, Controller viewer, int idx)
    {
        if (task.PlayerTaskType == PlayerTaskType.END_TURN)
            return new { type = "END_TURN", label = "结束回合" };
        if (task.PlayerTaskType == PlayerTaskType.CONCEDE)
            return new { type = "CONCEDE", label = "认输" };
        if (task.PlayerTaskType == PlayerTaskType.CHOOSE && task is ChooseTask ct)
        {
            if (task.Game.Step == Step.BEGIN_MULLIGAN)
            {
                var hand = task.Controller.HandZone.ToList();
                var repSlots = new List<int>();
                var keepSlots = new List<int>();
                for (int i = 0; i < hand.Count; i++)
                {
                    if (ct.Choices.Contains(hand[i].Id)) repSlots.Add(i);
                    else keepSlots.Add(i);
                }
                return new
                {
                    type = "KEEP_MULLIGAN",
                    keep_slots = keepSlots,
                    replace_slots = repSlots,
                    label = repSlots.Count == 0 ? "换牌: 全部保留" : $"换牌: 替换 {string.Join(",", repSlots)}",
                };
            }
            int optId = ct.Choices.FirstOrDefault();
            string cid = optId > 0 && task.Game.IdEntityDic.TryGetValue(optId, out var ent) ? (ent.Card?.Id ?? "") : "";
            return new
            {
                type = "CHOOSE_OPTION",
                choice_slot = idx,
                choice_card_id = cid,
                label = $"选择 #{idx + 1} ({cid})",
            };
        }

        string actType = task.PlayerTaskType switch
        {
            PlayerTaskType.PLAY_CARD => "PLAY_CARD",
            PlayerTaskType.MINION_ATTACK or PlayerTaskType.HERO_ATTACK => "ATTACK",
            PlayerTaskType.HERO_POWER => "USE_HERO_POWER",
            PlayerTaskType.ACTIVATE_LOCATION or PlayerTaskType.ACTIVATE_OLD_GOD => "ACTIVATE_OBJECT",
            PlayerTaskType.TRADE_CARD => "TRADE_CARD",
            PlayerTaskType.PREPARE_CARD => "PREPARE_CARD",
            _ => "END_TURN",
        };
        object? src = task.Source != null ? MakeRef(task.Source, viewer) : null;
        object? tgt = task.ActionTarget != null ? MakeRef(task.ActionTarget, viewer) : null;
        int? pos = task is PlayCardTask pct && pct.ZonePosition >= 0 ? pct.ZonePosition : null;
        int? chooseOne = task.ChooseOne > 0 ? task.ChooseOne - 1 : null;
        string sName = task.Source?.Card?.Name ?? task.Source?.Card?.Id ?? "";
        string tName = task.ActionTarget?.Card?.Name ?? task.ActionTarget?.Card?.Id ?? "";
        string lbl = string.IsNullOrEmpty(tName) ? $"{actType} {sName}".Trim() : $"{actType} {sName} -> {tName}";

        return new
        {
            type = actType,
            source = src,
            target = tgt,
            board_position = pos,
            choose_one_index = chooseOne,
            label = lbl,
        };
    }

    private static object MakeRef(IEntity e, Controller viewer) => new
    {
        zone = ZoneNameOf(e, viewer),
        slot = SlotOf(e),
        entity_id = e.Id,
        card_id = e.Card?.Id ?? "",
        name = e.Card?.Name ?? "",
    };

    private static string ZoneNameOf(IEntity e, Controller viewer)
    {
        bool own = e.Controller?.PlayerId == viewer.PlayerId;
        var ct = e.Card?.Type ?? CardType.INVALID;
        if (ct == CardType.HERO) return own ? "OWN_HERO" : "ENEMY_HERO";
        if (ct == CardType.HERO_POWER) return "OWN_HERO_POWER";
        if (e is IPlayable p && p.Zone?.Type == Zone.HAND) return "HAND";
        return own ? "OWN_BOARD" : "ENEMY_BOARD";
    }

    private static int SlotOf(IEntity e)
    {
        if (e.Card?.Type is CardType.HERO or CardType.HERO_POWER) return 0;
        var ctrl = e.Controller;
        if (ctrl == null) return 0;
        if (e is IPlayable p && p.Zone?.Type == Zone.HAND)
        {
            int idx = ctrl.HandZone.ToList().FindIndex(x => x.Id == e.Id);
            return idx >= 0 ? idx : 0;
        }
        int bidx = ctrl.BoardZone.ToList().FindIndex(x => x.Id == e.Id);
        return bidx >= 0 ? bidx : 0;
    }

    private static int Tag(IEntity? e, GameTag tag)
    {
        if (e == null) return 0;
        try { return e[tag]; }
        catch { return 0; }
    }

    private static readonly Dictionary<string, GameTag?> OptionalTagCache = new(StringComparer.Ordinal);

    private static int OptionalTag(IEntity? e, string tagName)
    {
        if (e == null) return 0;
        if (!OptionalTagCache.TryGetValue(tagName, out var parsed))
        {
            parsed = Enum.TryParse<GameTag>(tagName, out var gt) ? gt : null;
            OptionalTagCache[tagName] = parsed;
        }
        return parsed.HasValue ? Tag(e, parsed.Value) : 0;
    }

    private static int? TryNestedInt(JsonElement root, string objKey, string fieldKey)
    {
        if (root.TryGetProperty(objKey, out var obj) && obj.ValueKind == JsonValueKind.Object
            && obj.TryGetProperty(fieldKey, out var val) && val.ValueKind == JsonValueKind.Number
            && val.TryGetInt32(out int parsed))
            return parsed;
        return null;
    }

    private static string TryNestedStr(JsonElement root, string objKey, string fieldKey)
    {
        if (root.TryGetProperty(objKey, out var obj) && obj.ValueKind == JsonValueKind.Object
            && obj.TryGetProperty(fieldKey, out var val) && val.ValueKind == JsonValueKind.String)
            return val.GetString() ?? "";
        return "";
    }

    private static void WriteLine(object obj)
    {
        Console.WriteLine(JsonSerializer.Serialize(obj, JsonOpts));
        Console.Out.Flush();
    }
}
