--[[
SortieLog: logs weapon skill, melee and ranged damage against monsters, plus the
debuffs/buffs around each hit, so pDIF-cap status can be judged from damage spread.

Output:
  * CSV per session in <addon>/data/logs/<session>.csv
  * Optional live upload: batched HTTP POSTs to <url>/ingest/v2 (//slog http on), or
    one JSON object per UDP datagram on a LAN.

Commands (//slog ...):
  status                      Show settings and current flags.
  http on|off                 Live upload to the server (plain http; uses the token as your key).
  url <http://host[:port]>    Server address for live upload.
  flush                       Send queued rows now.
  udp on|off                  Toggle live UDP push (LAN only).
  host <ip-or-name> [port]    Set the server address (default port 5140).
  token <key>|clear           Your player key (http upload, and UDP if the server requires it).
  flag <name> [on|off]        Manual context flags (frailty, aria, sv_aria, ...). "flag bench" marks a
                              benchmark: a fight on something weak enough that your hits are capped.
  flags                       List active flags.  "flag clear" removes all.
  note <text>                 Write a free-text note row.
  hud on|off                  In-game advice box for your target (drag to move).
  lean on|off                 Don't upload per-hit rows for well-known targets (CSV keeps them).
  automode on|off             Apply the suggested WeaponskillMode automatically.
  profiles                    Refresh target profiles from the server now.
  checkparam                  Measure Accuracy now (/checkparam, output shown).
  autocheck on|off            Run /checkparam automatically (hidden) for new buff/gear states, and
                              /check a monster once you engage it in Temenos or Apollyon (its level).
  acc <main> [sub]            Set Accuracy by hand for the current buff/gear state.
  new                         Start a new session/CSV file.
  update [force]              Install the newest addon from the server and reload ("force": even if
                              it isn't newer). The old file is kept as SortieLog.lua.bak.
  test                        Send a test row.
]]

_addon.name = 'SortieLog'
_addon.author = 'Kalali'
_addon.version = '0.9.11'
_addon.commands = { 'slog', 'sortielog' }

local config = require('config')
local texts = require('texts')
local res = require('resources')
local packets = require('packets')
local socket = require('socket')

local SCHEMA_VERSION = 8   -- 8: 'gear' says which set a row was made in; 'gearset' and 'item' rows describe the sets
local COLUMNS = {
    'v', 't', 'session', 'seq', 'zone', 'kind', 'actor', 'actor_id', 'is_me', 'target', 'target_id',
    'target_hpp', 'ws', 'damage', 'crit', 'hand', 'msg', 'tp', 'job', 'buffs', 'mob_status',
    'flags', 'wall_same', 'wall_distinct', 'detail', 'attack', 'accuracy', 'acc_sub', 'weapon',
    'main_weapon', 'main_dmg', 'sub_weapon', 'sub_dmg', 'gear',
}

local defaults = {
    udp = { enabled = false, host = '192.168.1.50', port = 5140 },
    -- Live upload straight from the game. Plain http only: Windower's Lua has no TLS.
    http = { enabled = false, url = 'http://sortie.eventmoogle.com', resolved_host = '', resolved_ip = '' },
    token = '',     -- your player key (sent as X-Token)
    csv = true,
    autocheck = true,   -- run /checkparam (hidden) when buffs/gear reach an unmeasured state
    hud = { enabled = true, pos = { x = 400, y = 300 }, bg = { alpha = 170 }, padding = 6,
            text = { size = 10, font = 'Consolas' }, flags = { draggable = true } },
    lean = false,       -- don't upload per-hit rows for targets the server already knows well
    automode = false,   -- apply the suggested WeaponskillMode automatically
    modes = { below = 'Match', below_acc = 'Acc', capped = 'HighBuff', capped_acc = 'HighBuffAcc' },
    log_party = true,
    log_melee = true,
    only_targets = '', -- comma-separated monster names; empty logs every monster
}
local settings = config.load(defaults)

-- Magical, hybrid and fixed-damage weapon skills: Attack and the pDIF cap don't decide them.
local MAGIC_WS = {}
for _, name in ipairs({
    'Sanguine Blade',
    'Seraph Blade',
    'Red Lotus Blade',
    'Burning Blade',
    'Shining Blade',
    'Uriel Blade',
    'Aeolian Edge',
    'Cyclone',
    'Gust Slash',
    'Energy Drain',
    'Energy Steal',
    'Cataclysm',
    'Earth Crusher',
    'Rock Crusher',
    'Starburst',
    'Sunburst',
    'Shining Strike',
    'Seraph Strike',
    'Flash Nova',
    'Vidohunir',
    'Garland of Bliss',
    'Omniscience',
    'Myrkr',
    'Starlight',
    'Moonlight',
    'Herculean Slash',
    'Freezebite',
    'Frostbite',
    'Shadow of Death',
    'Dark Harvest',
    'Infernal Scythe',
    'Primal Rend',
    'Cloudsplitter',
    'Thunder Thrust',
    'Raiden Thrust',
    'Blade: Ei',
    'Blade: Yu',
    'Blade: Teki',
    'Blade: To',
    'Blade: Chi',
    'Tachi: Jinpu',
    'Tachi: Goten',
    'Tachi: Kagero',
    'Tachi: Koki',
    'Leaden Salute',
    'Wildfire',
    'Hot Shot',
    'Trueflight',
    'Flaming Arrow',
    'Atonement',
    'Tartarus Torpor',
    'Dagan',
}) do MAGIC_WS[name] = true end

-- Message IDs (Windower action_messages resource).
local MSG_MELEE_HIT, MSG_MELEE_CRIT, MSG_MELEE_MISS = 1, 67, 15
local MSG_RANGED = { [352] = 'hit', [353] = 'crit', [354] = 'miss', [576] = 'hit', [577] = 'hit' }
local MSG_WS_HIT, MSG_WS_MISS, MSG_WS_AOE = 185, 188, 264
local MSG_DEFEAT = { [6] = true, [20] = true, [97] = true, [113] = true, [406] = true, [605] = true, [646] = true }
local CAT_MELEE, CAT_RANGED, CAT_WS, CAT_SPELL, CAT_JA, CAT_STEP = 1, 2, 3, 4, 6, 14
local CAT_ITEM = 5        -- an item was used
local CAT_MOB_SKILL = 11  -- a monster's TP move landed
local BUFF_FOOD = 251
-- Action messages that carry damage dealt to the target (Windower resources, action_messages).
local function id_set(list) local out = {}; for _, id in ipairs(list) do out[id] = true end; return out end
local MSG_DAMAGE = id_set({ 1, 2, 67, 77, 110, 157, 185, 187, 197, 227, 252, 264, 265, 274, 281, 317, 352, 353,
                            379, 413, 522, 576, 577, 648, 650, 736, 747, 748, 749, 802, 803 })
local MSG_ADDED_DAMAGE = id_set({ 161, 163, 229 })            -- "Additional effect: N points of damage" (enspells...)
local MSG_SKILLCHAIN = id_set({ 196, 223, 288, 289, 290, 291, 292, 293, 294, 295, 296, 297, 298, 299, 300, 301,
                                302, 732, 767, 768 })
local MSG_SKILLCHAIN_HEAL = id_set({ 385, 386, 387, 388, 389, 390, 391, 392, 393, 394, 395, 396, 397, 398, 769, 770 })
-- Which skillchain each of those messages announces.
local SKILLCHAIN_NAMES = {
    [288] = 'Light', [289] = 'Darkness', [290] = 'Gravitation', [291] = 'Fragmentation', [292] = 'Distortion',
    [293] = 'Fusion', [294] = 'Compression', [295] = 'Liquefaction', [296] = 'Induration', [297] = 'Reverberation',
    [298] = 'Transfixion', [299] = 'Scission', [300] = 'Detonation', [301] = 'Impaction', [302] = 'Cosmic Elucidation',
    [732] = 'Universal Enlightenment', [767] = 'Radiance', [768] = 'Umbra',
    [385] = 'Light', [386] = 'Darkness', [387] = 'Gravitation', [388] = 'Fragmentation', [389] = 'Distortion',
    [390] = 'Fusion', [391] = 'Compression', [392] = 'Liquefaction', [393] = 'Induration', [394] = 'Reverberation',
    [395] = 'Transfixion', [396] = 'Scission', [397] = 'Detonation', [398] = 'Impaction', [769] = 'Radiance', [770] = 'Umbra',
}
-- Healing: "recovers N HP" from a spell or ability, and HP drained (which heals whoever drained it).
local MSG_HEAL = id_set({ 7, 24, 26, 102, 103, 122, 238, 263, 306, 318, 367 })
local MSG_DRAIN = id_set({ 187, 227, 274, 281 })
-- What became of a monster's attack on one of us, when it did no damage.
local TAKEN_OUTCOME = { [15] = 'evaded', [63] = 'evaded', [32] = 'evaded', [282] = 'evaded', [188] = 'evaded', [70] = 'parried',
                        [31] = 'shadows', [30] = 'anticipated', [33] = 'countered', [14] = 'countered', [69] = 'blocked',
                        [106] = 'intimidated' }
local WALL_WINDOW = 6

-------------------------------------------------------------------------------
-- Ruleset
--
-- What counts as what (which messages are damage, which weapon skills are magical, how long a
-- debuff lasts) and what an uploaded row carries are data, not code. The server hands out the
-- current ruleset (/api/rules.txt) and this file carries the one it was written with, so a new
-- message id or a leaner upload needs no new addon. A fetched ruleset is kept in
-- data/rules.txt and used from the next load on. The same answer says which addon version the
-- server wants, which is how you hear that this file itself is out of date.
-------------------------------------------------------------------------------

local DEFAULT_RULES = [==[
rules	5
addon	0.9.2	0.7.0
num	tally_seconds	30
set	damage	1,2,67,77,110,157,185,187,197,227,252,264,265,274,281,317,352,353,379,413,522,576,577,648,650,736,747,748,749,802,803
set	added_damage	161,163,229
set	skillchain	196,223,288,289,290,291,292,293,294,295,296,297,298,299,300,301,302,732,767,768
set	skillchain_heal	385,386,387,388,389,390,391,392,393,394,395,396,397,398,769,770
set	heal	7,24,26,102,103,122,238,263,306,318,367
set	drain	187,227,274,281
map	taken_outcome	15=evaded;63=evaded;32=evaded;282=evaded;188=evaded;70=parried;31=shadows;30=anticipated;33=countered;14=countered;69=blocked;106=intimidated
map	skillchain_name	288=Light;289=Darkness;290=Gravitation;291=Fragmentation;292=Distortion;293=Fusion;294=Compression;295=Liquefaction;296=Induration;297=Reverberation;298=Transfixion;299=Scission;300=Detonation;301=Impaction;302=Cosmic Elucidation;732=Universal Enlightenment;767=Radiance;768=Umbra;385=Light;386=Darkness;387=Gravitation;388=Fragmentation;389=Distortion;390=Fusion;391=Compression;392=Liquefaction;393=Induration;394=Reverberation;395=Transfixion;396=Scission;397=Detonation;398=Impaction;769=Radiance;770=Umbra
names	magic_ws	Sanguine Blade;Seraph Blade;Red Lotus Blade;Burning Blade;Shining Blade;Uriel Blade;Aeolian Edge;Cyclone;Gust Slash;Energy Drain;Energy Steal;Cataclysm;Earth Crusher;Rock Crusher;Starburst;Sunburst;Shining Strike;Seraph Strike;Flash Nova;Vidohunir;Garland of Bliss;Omniscience;Myrkr;Starlight;Moonlight;Herculean Slash;Freezebite;Frostbite;Shadow of Death;Dark Harvest;Infernal Scythe;Primal Rend;Cloudsplitter;Thunder Thrust;Raiden Thrust;Blade: Ei;Blade: Yu;Blade: Teki;Blade: To;Blade: Chi;Tachi: Jinpu;Tachi: Goten;Tachi: Kagero;Tachi: Koki;Leaden Salute;Wildfire;Hot Shot;Trueflight;Flaming Arrow;Atonement;Tartarus Torpor;Dagan
map	ja_seconds	Saboteur=60;Bolster=180;Blaze of Glory=60;Entrust=60;Ecliptic Attrition=60;Marcato=60;Soul Voice=180;Crooked Cards=60
map	dot_seconds	Dia=60;Dia II=120;Dia III=180;Diaga=60
map	def_down	Dia=-10.15625;Dia II=-15.234375;Dia III=-20.3125;Diaga=-10.15625;Light Shot=-2.734375;Box Step lv1=-5;Box Step lv2=-7;Box Step lv3=-9;Box Step lv4=-11;Box Step lv5=-13;Box Step lv6=-15;Box Step lv7=-17;Box Step lv8=-19;Box Step lv9=-21;Box Step lv10=-23
map	gear_text	pdl=Physical damage limit ?%+(%d+)%%
names	gear_conditions	Aftermath;Domain Invasion;Besieged;Pet;Automaton;Avatar;Wyvern;Luopan;Latent effect;Campaign;Dynamis;Reives
context	zone	flags	job	buffs	attack	accuracy	acc_sub	weapon	main_weapon	main_dmg	sub_weapon	sub_dmg	gear
record	1	melee	t	seq	actor_id	target_id	target_hpp	damage	crit	hand	msg	tp	mob_status
record	2	melee_miss	t	seq	actor_id	target_id	target_hpp	damage	crit	hand	msg	tp	mob_status
record	3	ws	t	seq	actor_id	target_id	target_hpp	ws	damage	msg	tp	wall_same	wall_distinct	mob_status
record	4	ws_miss	t	seq	actor_id	target_id	target_hpp	ws	damage	msg	tp	wall_same	wall_distinct	mob_status
record	5	ws_other	t	seq	actor_id	target_id	target_hpp	ws	damage	msg	tp	wall_same	wall_distinct	mob_status
record	6	party_melee	t	seq	actor_id	target_id	target_hpp	damage	crit	detail
record	7	party_damage	t	seq	actor_id	target_id	target_hpp	damage	crit	detail
record	8	party_action	t	seq	actor_id	target_id	target_hpp	damage	msg	detail	mob_status
record	9	status_on	t	seq	actor_id	target_id	target_hpp	detail	mob_status
record	10	status_off	t	seq	actor_id	target_id	target_hpp	detail	mob_status
record	11	state	t	seq	actor_id	target_id	target_hpp	mob_status
record	12	ranged	t	seq	actor_id	target_id	target_hpp	damage	crit	hand	msg	tp	mob_status
record	13	ranged_miss	t	seq	actor_id	target_id	target_hpp	damage	crit	hand	msg	tp	mob_status
record	14	food	t	seq	actor_id	detail
record	15	party_taken	t	seq	actor_id	target_id	target_hpp	damage	crit	detail
record	16	party_heal	t	seq	actor_id	damage	crit	detail
record	17	gearset	t	seq	actor_id	detail
record	18	item	t	seq	actor_id	detail
record	19	mob_level	t	seq	actor_id	target_id	target_hpp	detail
]==]

local rules = { version = 0, nums = {}, sets = {}, maps = {}, names = {}, context = {}, layouts = {},
                bound = {}, source = 'built in', addon_latest = nil, addon_minimum = nil, notified = nil }
local rules_meta = { next = 0, status = 'not fetched' }
local RULES_SECONDS = 1800

local function parse_rules(text)
    local out = { version = 0, nums = {}, sets = {}, maps = {}, names = {}, context = {}, layouts = {} }
    for line in (text or ''):gmatch('[^\r\n]+') do
        local parts = {}
        for part in (line .. '\t'):gmatch('(.-)\t') do parts[#parts + 1] = part end
        local what = parts[1]
        if what == 'rules' then
            out.version = tonumber(parts[2]) or 0
        elseif what == 'addon' then
            out.addon_latest, out.addon_minimum = parts[2], parts[3]
        elseif what == 'num' then
            out.nums[parts[2]] = tonumber(parts[3])
        elseif what == 'set' then
            local set = {}
            for id in (parts[3] or ''):gmatch('%d+') do set[tonumber(id)] = true end
            out.sets[parts[2]] = set
        elseif what == 'map' then
            local map = {}
            for pair in (parts[3] or ''):gmatch('[^;]+') do
                local k, v = pair:match('^(.-)=(.*)$')
                if k then map[tonumber(k) or k] = tonumber(v) or v end
            end
            out.maps[parts[2]] = map
        elseif what == 'names' then
            local set = {}
            for name in (parts[3] or ''):gmatch('[^;]+') do set[name] = true end
            out.names[parts[2]] = set
        elseif what == 'context' then
            for i = 2, #parts do out.context[#out.context + 1] = parts[i] end
        elseif what == 'record' then
            local columns, set = {}, {}
            for i = 4, #parts do columns[#columns + 1] = parts[i]; set[parts[i]] = true end
            out.layouts[parts[3]] = { code = parts[2], columns = columns, set = set }
        end
    end
    return out
end

local function refill(target, source)
    for k in pairs(target) do target[k] = nil end
    for k, v in pairs(source) do target[k] = v end
end

-- Ties one of this file's tables to a ruleset entry ('sets:damage'), so the table always holds
-- what the current ruleset says.
local function bind_rule(key, target)
    rules.bound[key] = target
    local kind, name = key:match('^(%a+):(.+)$')
    local from = rules[kind] and rules[kind][name]
    if from then refill(target, from) end
    return target
end

local function apply_rules(parsed, source)
    if not parsed or parsed.version < 1 or not next(parsed.layouts) or #parsed.context == 0 then return false end
    rules.version, rules.source = parsed.version, source
    rules.nums, rules.sets, rules.maps, rules.names = parsed.nums, parsed.sets, parsed.maps, parsed.names
    rules.context, rules.layouts = parsed.context, parsed.layouts
    rules.context_set = {}
    for _, column in ipairs(rules.context) do rules.context_set[column] = true end
    if parsed.addon_latest then rules.addon_latest, rules.addon_minimum = parsed.addon_latest, parsed.addon_minimum end
    for key, target in pairs(rules.bound) do
        local kind, name = key:match('^(%a+):(.+)$')
        local from = rules[kind] and rules[kind][name]
        if from then refill(target, from) end
    end
    return true
end

local function version_number(text)
    local a, b, c = tostring(text or ''):match('^(%d+)%.(%d+)%.?(%d*)')
    return (tonumber(a) or 0) * 1e6 + (tonumber(b) or 0) * 1e3 + (tonumber(c) or 0)
end

-- What to say about this addon's own version, or nil if it's current.
local function upgrade_notice()
    local mine = version_number(_addon.version)
    if rules.addon_minimum and mine < version_number(rules.addon_minimum) then
        return ('SortieLog %s or newer is needed by the server (this is %s). Type //slog update to install it.')
            :format(rules.addon_minimum, _addon.version), true
    end
    if rules.addon_latest and mine < version_number(rules.addon_latest) then
        return ('SortieLog %s is available (this is %s). Type //slog update to install it.'):format(rules.addon_latest, _addon.version), false
    end
end

local function announce_upgrade()
    local text, needed = upgrade_notice()
    if text and rules.notified ~= text then
        rules.notified = text
        windower.add_to_chat(needed and 167 or 207, text)
    end
end

local function rules_path()
    return windower.addon_path .. 'data/rules.txt'
end

apply_rules(parse_rules(DEFAULT_RULES), 'built in')
do   -- a newer ruleset saved from an earlier session wins over the built-in one
    local file = io.open(rules_path(), 'r')
    if file then
        local saved = parse_rules(file:read('*a'))
        file:close()
        if saved.version > rules.version then apply_rules(saved, 'saved') end
    end
end
bind_rule('sets:damage', MSG_DAMAGE)
bind_rule('sets:added_damage', MSG_ADDED_DAMAGE)
bind_rule('sets:skillchain', MSG_SKILLCHAIN)
bind_rule('sets:skillchain_heal', MSG_SKILLCHAIN_HEAL)
bind_rule('maps:skillchain_name', SKILLCHAIN_NAMES)
bind_rule('names:magic_ws', MAGIC_WS)
bind_rule('sets:heal', MSG_HEAL)
bind_rule('sets:drain', MSG_DRAIN)
bind_rule('maps:taken_outcome', TAKEN_OUTCOME)

local state = {
    me_id = nil,
    party = {},          -- [mob_id] = true for party/alliance members
    pets = {},           -- [pet mob_id] = owner mob_id, for party members' pets
    party_refreshed = 0,
    pending_ws = nil,    -- { tp, t, ws_id } captured from the outgoing WS packet
    mob_tags = {},       -- [mob_id] = { [key] = { label, expires } } debuffs seen on each monster
    my_buff_names = {},  -- [buff id] = { names, newest first }: songs, rolls and Fury as cast on you
    mob_level = {},      -- [mob id] = level from /check, in zones where the run sets it (Temenos, Apollyon)
    level_checked = {},  -- [mob id] = true once it's been /checked automatically after you engaged it
    last_roll = {},      -- [corsair id] = { name, cc } their latest roll, for Double-Up
    fury = {},           -- [geomancer id] = the Geo-Fury label they last cast, for a later Ecliptic Attrition
    auras = {},          -- [key] = { label, expires } effects that follow a player (Indi-, Entrust)
    tally = {},          -- [actor:mob] = running melee totals for a party member, sent every 30 s
    recent_ja = {},      -- [actor_id] = { [ability] = time } for Saboteur, Bolster, Blaze of Glory...
    geo = {},            -- [caster_id] = { spell, mob_id, label, t, seen } active Geo- bubbles
    acc_cache = {},      -- [signature] = { main, sub, t } Accuracy measured under that buff/gear state
    sig = nil,           -- current buff + gear signature
    sig_since = 0,
    last_autocheck = 0,
    check = nil,         -- open /checkparam capture window { sig, t, hide, parts }
    tick = 0,
    last_ws = nil,       -- { name, attack, t, pdl }: Attack when your last weapon skill landed, and the damage limit that set lists
    gear_seen = {},      -- [signature] = true once this session has described the set
    items_seen = {},     -- [item id] = true once this session has described the item
    advice = nil,
    suggested = nil, suggested_since = 0, applied_mode = nil,
    last_heartbeat = 0,
    tp_peak = {},        -- [mob_id] = highest TP seen on a party member since their last weapon skill
    tp_hold = {},        -- [mob_id] = time before which their TP readings are ignored
    item_used = nil,     -- { id, t }: the last item you used, until it's known whether it was food
    food = nil,          -- name of the food you're under, when the addon saw you eat it
    food_zone = nil,     -- zone the food row was last logged in (it's logged again in each zone)
    ws_history = {},     -- [mob_id] = { ws names, most recent last }
    flags = {},          -- [flag] = true
    attack = nil,        -- main-hand Attack from the 0x061 status packet
    accuracy = nil,      -- main/sub Accuracy from /checkparam or //slog acc
    acc_sub = nil,
    weapon = nil,        -- main weapon skill type, e.g. 'Club', 'Great Sword'
    main_weapon = nil, main_dmg = nil,   -- equipped weapons and their base DMG (item data;
    sub_weapon = nil, sub_dmg = nil,     -- augments such as DMG+10 aren't included)
    session = nil,
    seq = 0,             -- per-session row counter; the server dedupes on (uploader, session, seq)
    file = nil,
    ip = nil,
}

local udp = socket.udp()
udp:settimeout(0)

-------------------------------------------------------------------------------
-- Encoding helpers
-------------------------------------------------------------------------------

local function json_escape(s)
    return (s:gsub('[%c"\\]', function(c)
        if c == '"' then return '\\"' end
        if c == '\\' then return '\\\\' end
        if c == '\n' then return '\\n' end
        if c == '\r' then return '\\r' end
        if c == '\t' then return '\\t' end
        return string.format('\\u%04x', c:byte())
    end))
end

local function json_encode(row)
    local parts = {}
    for _, key in ipairs(COLUMNS) do
        local value = row[key]
        if value ~= nil then
            local encoded
            if type(value) == 'number' then
                encoded = (value == math.floor(value) and math.abs(value) < 1e15)
                    and string.format('%d', value) or string.format('%.3f', value)
            elseif type(value) == 'boolean' then
                encoded = value and 'true' or 'false'
            else
                encoded = '"' .. json_escape(tostring(value)) .. '"'
            end
            parts[#parts + 1] = '"' .. key .. '":' .. encoded
        end
    end
    if settings.token ~= '' then
        parts[#parts + 1] = '"token":"' .. json_escape(settings.token) .. '"'
    end
    return '{' .. table.concat(parts, ',') .. '}'
end

local function csv_field(value)
    if value == nil then return '' end
    local s
    if type(value) == 'number' then
        s = (value == math.floor(value)) and string.format('%d', value) or string.format('%.3f', value)
    else
        s = tostring(value)
    end
    if s:find('[,"\r\n]') then
        s = '"' .. s:gsub('"', '""') .. '"'
    end
    return s
end

local function csv_line(row)
    local fields = {}
    for i, key in ipairs(COLUMNS) do fields[i] = csv_field(row[key]) end
    return table.concat(fields, ',')
end

-------------------------------------------------------------------------------
-- Output
-------------------------------------------------------------------------------

local function is_ip(host)
    return host and host:match('^%d+%.%d+%.%d+%.%d+$') ~= nil
end

-- Name lookups block the whole game until they answer. Looking up an address that is already
-- an IP is worse: it becomes a reverse lookup, which on a home network waits out a ~10 s
-- timeout. So: never look up an IP, and never look anything up for a feature that's off.
local function resolve_host()
    local host = settings.udp.host
    if not settings.udp.enabled then
        state.ip = nil
    elseif is_ip(host) then
        state.ip = host
    else
        state.ip = (socket.dns and socket.dns.toip and socket.dns.toip(host)) or host
    end
end

local function close_file()
    if state.file then
        state.file:close()
        state.file = nil
    end
end

local function open_session()
    close_file()
    state.session = os.date('%Y%m%d-%H%M%S')
    state.seq = 0
    if not settings.csv then return end
    local dir = windower.addon_path .. 'data/'
    if not windower.dir_exists(dir) then windower.create_dir(dir) end
    dir = dir .. 'logs/'
    if not windower.dir_exists(dir) then windower.create_dir(dir) end
    local file, err = io.open(dir .. state.session .. '.csv', 'a')
    if not file then
        windower.add_to_chat(167, 'SortieLog: cannot open CSV: ' .. tostring(err))
        return
    end
    file:write(table.concat(COLUMNS, ','), '\n')
    file:flush()
    state.file = file
end

-------------------------------------------------------------------------------
-- Live HTTP upload (non-blocking)
--
-- Rows are queued and POSTed to <url>/ingest/v2 every few seconds, in the compact format below. The socket is
-- non-blocking and advanced a little on every rendered frame, so the game never waits on
-- the network. Rows leave the queue only after the server answers 2xx; on failure they're
-- retried with backoff. Everything is also in the CSV, and the server ignores duplicates.
-------------------------------------------------------------------------------

local HTTP_FLUSH_SECONDS = 5
local HTTP_MAX_BATCH = 500
local HTTP_MAX_QUEUE = 20000
local HTTP_TIMEOUT = 15
local HTTP_RESOLVE_RETRY = 300

local http = {
    queue = {},        -- rows waiting for upload, oldest first
    request = nil,     -- in-flight request state
    target = nil,      -- { host, port, base, ip }
    next_attempt = 0,
    last_send = 0,
    backoff = HTTP_FLUSH_SECONDS,
    last_resolve = 0,
    sent = 0,
    status = 'idle',
    warned = nil,
}

local function parse_http_url(url)
    local scheme, rest = tostring(url or ''):match('^(%a+)://(.+)$')
    if not scheme then return nil, 'url must look like http://host' end
    if scheme:lower() ~= 'http' then
        return nil, 'only http:// works from inside the game (Windower Lua has no TLS)'
    end
    local hostport, path = rest:match('^([^/]+)(.*)$')
    local host, port = hostport:match('^(.-):(%d+)$')
    host = host or hostport
    return { host = host, port = tonumber(port) or 80, base = (path or ''):gsub('/+$', '') }
end

-- The server's address is remembered in the settings, so loading the addon needs no lookup at
-- all. It is looked up again (force) only after uploads have been failing for a while, in case
-- the address changed.
local function http_resolve(force)
    http.last_resolve = socket.gettime()
    local target, err = parse_http_url(settings.http.url)
    if not target then
        http.target, http.status = nil, err
        return false
    end
    if is_ip(target.host) then
        target.ip = target.host
    elseif not force and settings.http.resolved_host == target.host and is_ip(settings.http.resolved_ip) then
        target.ip = settings.http.resolved_ip
    else
        target.ip = socket.dns and socket.dns.toip and socket.dns.toip(target.host)   -- blocks briefly
        if target.ip then
            settings.http.resolved_host, settings.http.resolved_ip = target.host, target.ip
            pcall(config.save, settings)
        elseif settings.http.resolved_host == target.host and is_ip(settings.http.resolved_ip) then
            target.ip = settings.http.resolved_ip   -- lookup failed: keep using the last known address
        end
    end
    if not target.ip then
        http.target, http.status = nil, 'cannot resolve ' .. target.host
        return false
    end
    http.target = target
    return true
end

local function http_note(status, text)
    http.status = status
    if text and http.warned ~= status then
        windower.add_to_chat(167, 'SortieLog upload: ' .. text)
    end
    http.warned = text and status or nil
end

-- Target profiles from the server (/api/profiles.txt): base DEF/EVA and measured debuff effects,
-- so advice can be worked out here every frame without asking the server.
local PROFILE_SECONDS = 120
local profiles = {}            -- [target name] = { def, eva, eva_max, level, confident, def_effects, eva_effects, base_includes, weak, strong }
local profiles_meta = { fetched = 0, next = 0, count = 0, status = 'not fetched' }
local profile_for   -- (name, mob id) -> profile, label; defined once the context helpers exist

local function parse_effects(text, out)
    for pair in (text or ''):gmatch('[^;]+') do
        local tag, value = pair:match('^(.-)=([%-%d%.]+)$')
        if tag then out[tag] = tonumber(value) end
    end
    return out
end

local function parse_profiles(body)
    local parsed, count = {}, 0
    for line in body:gmatch('[^\n]+') do
        local f = {}
        for field in (line .. '\t'):gmatch('([^\t]*)\t') do f[#f + 1] = field end
        if #f >= 6 and f[1] ~= '' then
            local includes = {}
            for tag in (f[9] or ''):gmatch('[^;]+') do includes[tag] = true end
            parsed[f[1]] = { def = tonumber(f[2]), eva = tonumber(f[3]), eva_max = tonumber(f[4]),
                             level = tonumber(f[5]) or 0, confident = f[6] == '1',
                             def_effects = parse_effects(f[7], {}), eva_effects = parse_effects(f[8], {}),
                             base_includes = includes,
                             weak = f[10] ~= '' and f[10] or nil, strong = f[11] ~= '' and f[11] or nil }
            count = count + 1
        end
    end
    return parsed, count
end

local function dechunk(body)
    local out, pos = {}, 1
    while true do
        local line_end = body:find('\r\n', pos, true)
        if not line_end then break end
        local size = tonumber(body:sub(pos, line_end - 1):match('^%x+') or '', 16)
        if not size or size == 0 then break end
        out[#out + 1] = body:sub(line_end + 2, line_end + 1 + size)
        pos = line_end + 2 + size + 2
    end
    return table.concat(out)
end

local function http_finish(ok, detail, code, body)
    local request = http.request
    http.request = nil
    if request and request.tcp then pcall(request.tcp.close, request.tcp) end
    local now = socket.gettime()
    if request and request.kind == 'rules' then
        local parsed = ok and parse_rules(body or '') or nil
        if parsed and parsed.version >= 1 then
            if parsed.version ~= rules.version and apply_rules(parsed, 'server') then
                local file = io.open(rules_path(), 'w')
                if file then file:write(body); file:close() end
                windower.add_to_chat(207, ('SortieLog: rules updated to version %d'):format(parsed.version))
            elseif parsed.addon_latest then
                rules.addon_latest, rules.addon_minimum = parsed.addon_latest, parsed.addon_minimum
            end
            rules_meta.status, rules_meta.next = 'current', now + RULES_SECONDS
            announce_upgrade()
        else
            rules_meta.status = 'fetch failed: ' .. tostring(detail or 'unreadable')
            rules_meta.next = now + 300
        end
        return
    end
    if request and request.kind == 'addon' then
        return http.update_finish(ok, detail, body)
    end
    if request and request.kind == 'profiles' then
        if ok then
            local parsed, count = parse_profiles(body or '')
            profiles, profiles_meta.count = parsed, count
            profiles_meta.fetched, profiles_meta.status = now, ('%d targets'):format(count)
            profiles_meta.next = now + PROFILE_SECONDS
        else
            profiles_meta.status = 'fetch failed: ' .. tostring(detail)
            profiles_meta.next = now + 60
        end
        return
    end
    if ok then
        local rest = {}
        for i = request.count + 1, #http.queue do rest[#rest + 1] = http.queue[i] end
        http.queue = rest
        http.sent = http.sent + request.count
        http.backoff = HTTP_FLUSH_SECONDS
        http.next_attempt = now
        if http.warned then windower.add_to_chat(207, 'SortieLog upload: working again') end
        http_note('ok', nil)
    else
        http.next_attempt = now + http.backoff
        http.backoff = math.min(http.backoff * 2, 120)
        http_note(detail, detail .. ' (retrying; rows are safe in the CSV)')
        if now - http.last_resolve > HTTP_RESOLVE_RETRY then http_resolve(true) end
    end
end

local function http_open(kind, data, count)
    local target = http.target
    local tcp = socket.tcp()
    tcp:settimeout(0)
    http.request = { kind = kind, tcp = tcp, data = data, sent = 0, buffer = '', count = count or 0,
                     phase = 'connect', started = socket.gettime() }
    local ok, err = tcp:connect(target.ip, target.port)
    if not ok and err ~= 'timeout' and err ~= 'Operation already in progress' then
        http_finish(false, 'connect failed: ' .. tostring(err))
    end
end

local function host_header()
    local target = http.target
    return target.port == 80 and target.host or (target.host .. ':' .. target.port)
end

local function key()
    return (settings.token:gsub('^%s+', ''):gsub('%s+$', ''))
end

-- The upload format: typed records laid out by the ruleset, with whatever rarely changes
-- (zone, job, buffs, Attack, weapon...) sent only when it does. Each upload describes itself:
-- the layouts it uses are in it, so the server needs no memory of which ruleset this addon had.
-- A row that fits no layout is written out in full, so nothing is ever lost to a stale ruleset.
local WIRE_ESCAPES = { ['\\'] = '\\\\', ['\t'] = '\\t', ['\n'] = '\\n', ['\r'] = '\\r' }
local WIRE_SPECIAL = { v = true, session = true, kind = true, actor = true, is_me = true, target = true }

local function wire_value(value)
    if value == nil then return '' end
    if type(value) == 'number' then
        return (value == math.floor(value) and math.abs(value) < 1e15)
            and string.format('%d', value) or string.format('%.3f', value)
    end
    return (tostring(value):gsub('[\\\t\n\r]', WIRE_ESCAPES))
end

local function present(value)
    return value ~= nil and value ~= ''
end

local function encode_batch(rows, count)
    local first = rows[1]
    local base = math.floor(first.t or 0)
    local out = { table.concat({ 'SLOG2', wire_value(first.v), wire_value(first.session), string.format('%d', base) }, '\t'),
                  'K\t' .. table.concat(rules.context, '\t') }
    local sent_layouts, actors, targets, current = {}, {}, {}, {}
    for index = 1, count do
        local row = rows[index]
        local layout = rules.layouts[row.kind]
        local fits = layout and present(row.actor_id) and (present(row.target_id) or not present(row.target))
            and row.v == first.v and row.session == first.session
        if fits then
            for _, column in ipairs(COLUMNS) do
                if present(row[column]) and not (layout.set[column] or rules.context_set[column] or WIRE_SPECIAL[column]) then
                    fits = false
                    break
                end
            end
        end
        if not fits then
            local cells = { 'G' }
            for _, column in ipairs(COLUMNS) do
                if present(row[column]) then cells[#cells + 1] = column .. '=' .. wire_value(row[column]) end
            end
            out[#out + 1] = table.concat(cells, '\t')
        else
            local slot = row.is_me == 1 and 1 or 0
            local cells = {}
            for i, column in ipairs(rules.context) do cells[i] = wire_value(row[column]) end
            local values = table.concat(cells, '\t')
            if current[slot] ~= values then
                current[slot] = values
                out[#out + 1] = 'C' .. slot .. '\t' .. values
            end
            local who = slot .. '\t' .. wire_value(row.actor)
            if actors[row.actor_id] ~= who then
                actors[row.actor_id] = who
                out[#out + 1] = 'A\t' .. wire_value(row.actor_id) .. '\t' .. who
            end
            if present(row.target_id) and targets[row.target_id] ~= wire_value(row.target) then
                targets[row.target_id] = wire_value(row.target)
                out[#out + 1] = 'T\t' .. wire_value(row.target_id) .. '\t' .. wire_value(row.target)
            end
            if not sent_layouts[layout.code] then
                sent_layouts[layout.code] = true
                out[#out + 1] = 'L\t' .. layout.code .. '\t' .. row.kind .. '\t' .. table.concat(layout.columns, '\t')
            end
            cells = { 'R' .. layout.code }
            for _, column in ipairs(layout.columns) do
                local value = row[column]
                if column == 't' and value ~= nil then
                    cells[#cells + 1] = string.format('%d', math.floor((value - base) * 1000 + 0.5))
                else
                    cells[#cells + 1] = wire_value(value)
                end
            end
            out[#out + 1] = table.concat(cells, '\t')
        end
    end
    return table.concat(out, '\n') .. '\n'
end

local function http_start()
    local count = math.min(#http.queue, HTTP_MAX_BATCH)
    local body = encode_batch(http.queue, count)
    local data = ('POST %s/ingest/v2 HTTP/1.1\r\nHost: %s\r\nContent-Type: text/plain; charset=utf-8\r\n'
        .. 'X-Token: %s\r\nUser-Agent: SortieLog/%s\r\nContent-Length: %d\r\nConnection: close\r\n\r\n'):format(
        http.target.base, host_header(), key(), _addon.version, #body) .. body
    http.last_send = socket.gettime()
    http_open('upload', data, count)
end

local function rules_start()
    rules_meta.next = socket.gettime() + 60   -- guard; set properly when it finishes
    local data = ('GET %s/api/rules.txt HTTP/1.1\r\nHost: %s\r\nUser-Agent: SortieLog/%s\r\n'
        .. 'Connection: close\r\n\r\n'):format(http.target.base, host_header(), _addon.version)
    http_open('rules', data)
end

local function profiles_start()
    profiles_meta.next = socket.gettime() + 30   -- guard; set properly when it finishes
    local data = ('GET %s/api/profiles.txt HTTP/1.1\r\nHost: %s\r\nUser-Agent: SortieLog/%s\r\n'
        .. 'Connection: close\r\n\r\n'):format(http.target.base, host_header(), _addon.version)
    http_open('profiles', data)
end

-- //slog update: the newest addon, from the server (it fetches it from GitHub's main branch,
-- since Windower's Lua has no TLS). Nothing is replaced unless the download is this addon,
-- newer than this one (or "force"), and compiles. The old file is kept as SortieLog.lua.bak.
function http.update_start()
    local data = ('GET %s/api/addon.lua HTTP/1.1\r\nHost: %s\r\nUser-Agent: SortieLog/%s\r\n'
        .. 'Connection: close\r\n\r\n'):format(http.target.base, host_header(), _addon.version)
    http_open('addon', data)
end

function http.update_finish(ok, detail, body)
    local function tell(text, bad) windower.add_to_chat(bad and 167 or 207, 'SortieLog update: ' .. text) end
    local force = http.update_force
    http.update_force = nil
    if not ok then return tell("couldn't download it (" .. tostring(detail) .. '); nothing was changed', true) end
    local version = body and body:match("_addon%.version%s*=%s*'([%d%.]+)'")
    if not version or not body:find("_addon.name = 'SortieLog'", 1, true) then
        return tell("the server didn't send SortieLog.lua; nothing was changed", true)
    end
    if not force and version_number(version) <= version_number(_addon.version) then
        return tell(('this is %s and the newest is %s, so there is nothing to install'):format(_addon.version, version))
    end
    local chunk, err = (loadstring or load)(body, '=SortieLog.lua')   -- compiled only, never run here
    if not chunk then return tell("the download doesn't compile (" .. tostring(err) .. '); nothing was changed', true) end
    local path = windower.addon_path .. 'SortieLog.lua'
    local current = io.open(path, 'rb')
    if current then
        local old = current:read('*a')
        current:close()
        local backup = io.open(path .. '.bak', 'wb')
        if not backup or not backup:write(old) then
            if backup then backup:close() end
            return tell("couldn't keep a copy of this version as SortieLog.lua.bak; nothing was changed", true)
        end
        backup:close()
    end
    local file = io.open(path, 'wb')
    local written = file and file:write(body)
    if file then file:close() end
    if not written then
        return tell("couldn't write SortieLog.lua (the old one is in SortieLog.lua.bak)", true)
    end
    tell(('installed %s (this was %s); reloading'):format(version, _addon.version))
    windower.send_command('lua reload sortielog')
end

local function http_step()
    local request = http.request
    if socket.gettime() - request.started > HTTP_TIMEOUT then
        return http_finish(false, 'request timed out')
    end
    local tcp = request.tcp
    if request.phase == 'connect' then
        local _, writable = socket.select(nil, { tcp }, 0)
        if not writable or not writable[1] then return end
        request.phase = 'send'
    end
    if request.phase == 'send' then
        local last, err, partial = tcp:send(request.data, request.sent + 1)
        if last then
            request.sent = last
        elseif err == 'timeout' then
            request.sent = partial or request.sent
        else
            return http_finish(false, 'send failed: ' .. tostring(err))
        end
        if request.sent >= #request.data then request.phase = 'receive' end
        return
    end
    local chunk, err, partial = tcp:receive(4096)
    request.buffer = request.buffer .. (chunk or partial or '')
    local code = tonumber(request.buffer:match('^HTTP/%d%.%d (%d%d%d)'))
    local closed = err and err ~= 'timeout'
    if request.kind == 'profiles' or request.kind == 'rules' or request.kind == 'addon' then
        -- Needs the whole body: read until the server closes (Connection: close).
        if not closed then return end
        if not code or code < 200 or code >= 300 then
            return http_finish(false, 'HTTP ' .. tostring(code))
        end
        local head_end = request.buffer:find('\r\n\r\n', 1, true)
        local headers = head_end and request.buffer:sub(1, head_end) or ''
        local body = head_end and request.buffer:sub(head_end + 4) or ''
        if headers:lower():find('transfer%-encoding:%s*chunked') then body = dechunk(body) end
        return http_finish(true, nil, code, body)
    end
    if code and code >= 200 and code < 300 then return http_finish(true) end
    -- For errors, wait for the headers (or the close) so the message can say who answered.
    if code and (request.buffer:find('\r\n\r\n', 1, true) or closed) then
        local server = request.buffer:match('\r\n[Ss]erver:%s*([^\r\n]+)') or 'unknown server'
        local where = (' from %s at %s'):format(server, http.target and http.target.ip or '?')
        if code == 401 then return http_finish(false, 'server rejected the key (//slog token <key>)' .. where) end
        return http_finish(false, 'HTTP ' .. code .. where)
    end
    if closed then
        http_finish(false, 'connection ' .. tostring(err) .. ' before a reply')
    end
end

local function http_poll()
    if not settings.http.enabled and not http.update_wanted and not http.request then return end
    if http.request then return http_step() end
    local now = socket.gettime()
    if not http.target and (now - http.last_resolve < 30 or not http_resolve()) then
        http.next_attempt = math.max(http.next_attempt, now + 30)
        return
    end
    if http.update_wanted then   -- //slog update: works with uploads off too
        http.update_wanted = nil
        return http.update_start()
    end
    if not settings.http.enabled then return end
    if now >= rules_meta.next then
        return rules_start()
    end
    if (settings.hud.enabled or settings.lean or settings.automode) and now >= profiles_meta.next then
        return profiles_start()
    end
    if #http.queue == 0 then return end
    if now < http.next_attempt or now - http.last_send < HTTP_FLUSH_SECONDS then return end
    if settings.token == '' then
        http_note('no key', 'no key set (//slog token <key>)')
        http.next_attempt = now + 30
        return
    end
    http_start()
end

local function http_enqueue(row)
    local queue = http.queue
    queue[#queue + 1] = row
    if #queue > HTTP_MAX_QUEUE then
        local rest = {}
        for i = #queue - HTTP_MAX_QUEUE + 1, #queue do rest[#rest + 1] = queue[i] end
        http.queue = rest   -- oldest rows stay in the CSV only
    end
end

local tally_add, tally_flush   -- defined with the damage totals below
local party_tp_used            -- defined with the action handling below
local levels = {}   -- a monster's level from /check: levels.note(mob id, level), levels.check(mob); defined below
local LEAN_KINDS = { melee = true, melee_miss = true, ranged = true, ranged_miss = true }

local after_emit   -- (row): set once the context helpers exist; describes a gear set the first time it's seen
local function emit(row)
    state.seq = state.seq + 1
    row.v = SCHEMA_VERSION
    row.session = state.session
    row.seq = state.seq
    local line = csv_line(row)
    if state.file then
        state.file:write(line, '\n')
        state.file:flush()
    end
    -- Lean mode: per-hit rows against targets that are already well known stay in the CSV only.
    local known_profile = row.target and profile_for and profile_for(row.target, row.target_id)
    local known = known_profile and known_profile.confident
    if settings.http.enabled and not (settings.lean and known and LEAN_KINDS[row.kind]) then
        http_enqueue(row)
    end
    if settings.udp.enabled and state.ip then
        pcall(udp.sendto, udp, json_encode(row), state.ip, settings.udp.port)
    end
    if after_emit then after_emit(row) end
end

-------------------------------------------------------------------------------
-- Context
-------------------------------------------------------------------------------

local function names_from_set(set)
    local list = {}
    for name in pairs(set) do list[#list + 1] = name end
    table.sort(list)
    return table.concat(list, ';')
end

local function refresh_party(force)
    local now = os.clock()
    if not force and now - state.party_refreshed < 5 then return end
    state.party_refreshed = now
    state.party, state.pets = {}, {}
    local player = windower.ffxi.get_player()
    if player then state.me_id = player.id end
    local party = windower.ffxi.get_party()
    if not party then return end
    for key, member in pairs(party) do
        if type(member) == 'table' and type(key) == 'string' and key:match('^[pa]%d+$') and member.mob then
            state.party[member.mob.id] = true
            local pet = member.mob.pet_index and member.mob.pet_index > 0 and windower.ffxi.get_mob_by_index(member.mob.pet_index)
            if pet then state.pets[pet.id] = member.mob.id end
        end
    end
end

local function target_allowed(name)
    if settings.only_targets == '' then return true end
    for wanted in settings.only_targets:gmatch('[^,]+') do
        if wanted:match('^%s*(.-)%s*$'):lower() == name:lower() then return true end
    end
    return false
end

local function monster_target(id)
    if state.party[id] then return nil end
    local mob = windower.ffxi.get_mob_by_id(id)
    if not mob or not mob.is_npc or (mob.spawn_type and mob.spawn_type ~= 16) then return nil end
    if not target_allowed(mob.name or '') then return nil end
    return mob
end

local function player_context()
    local player = windower.ffxi.get_player()
    if not player then return {} end
    local buffs, seen = {}, {}
    for _, id in ipairs(player.buffs or {}) do
        local buff = res.buffs[id]
        if buff then
            -- A song, roll or Fury is named as it was cast (Valor Minuet V+Marcato, Chaos Roll 11+CC,
            -- Geo-Fury+Bolster), not by the client's generic name: the newest that landed with this
            -- buff, one for each copy of it you have.
            seen[id] = (seen[id] or 0) + 1
            local names = state.my_buff_names[id]
            -- (Geomancy's own Attack Boost, 549, is a Fury even when its cast wasn't seen.)
            buffs[#buffs + 1] = names and names[seen[id]] or (id == 549 and 'Fury') or buff.en
        end
    end
    table.sort(buffs)
    local job = tostring(player.main_job or '') .. '/' .. tostring(player.sub_job or '')
    return { job = job, buffs = table.concat(buffs, ';') }
end

-- A zone's name. Sortie's Outer Ra'Kaznar shards ([U1], [U2], [U3]) are one place, named as
-- one, "Outer Ra'Kaznar [U]", as the server stores them, so a monster isn't split by its shard.
-- id: a zone's id (the current zone if nil). (Not a local of its own: the main chunk is at Lua's limit.)
local function zone_name(id)
    local info = not id and windower.ffxi.get_info()
    id = id or (info and info.zone)
    local zone = id and res.zones[id]
    return zone and (zone.en:gsub(' %[U%d%]$', ' [U]')) or (id and tostring(id)) or ''
end

-------------------------------------------------------------------------------
-- Damage totals
--
-- Logging every swing, spell and pet attack of every party member would multiply the upload
-- several times over, and nothing needs them one by one. So they are added up per player,
-- monster and source (swings, hits, crits, damage, best hit) and sent as one row every
-- TALLY_SECONDS: 'party_melee' for melee and ranged swings, 'party_damage' for the rest
-- (magic, ability, pet, skillchain, added = enspell-style additional effects). The server sums
-- those rows; an average is just damage / hits. Together with the per-hit rows (weapon skills,
-- your own melee) that is all the damage the game reports on a monster, which is what lets the
-- server estimate its HP. Damage over time (Dia, Bio, helixes, poison) is never reported.
-------------------------------------------------------------------------------

local TALLY_SECONDS = 30

-- `name` says what it was within its source: the spell or ability, the skillchain, the added
-- effect. Each name is totalled on its own, so the server can list them.
-- One running total. row_kind is nil for damage dealt (the row kind then follows the source),
-- 'party_taken' for damage a party member took from `mob`, 'party_heal' for healing done on `to`.
local function tally_record(row_kind, actor_id, actor_name, mob, source, name, to)
    local zone = zone_name()   -- kept: a total still open when you zone is sent after, in the new zone
    local key = table.concat({ zone, row_kind or '', actor_id, mob and mob.id or 0, source, name or '', to or '' }, ':')
    local now = socket.gettime()
    local t = state.tally[key]
    if not t then
        t = { zone = zone, row_kind = row_kind, actor = actor_name, actor_id = actor_id, target = mob and mob.name or nil,
              target_id = mob and mob.id or nil, source = source, name = name, to = to,
              swings = 0, hits = 0, crits = 0, damage = 0, best = 0, rounds = 0, first = now, outcomes = {} }
        state.tally[key] = t
    end
    t.last = now
    return t
end

local function tally_count(t, amount, crit)
    t.swings = t.swings + 1
    if amount then
        t.hits = t.hits + 1
        t.damage = t.damage + amount
        if amount > t.best then t.best = amount end
        if crit then t.crits = t.crits + 1 end
    end
end

tally_add = function(actor_id, actor_name, mob, source, outcome, damage, name)
    local t = tally_record(nil, actor_id, actor_name, mob, source, name)
    tally_count(t, outcome ~= 'miss' and (damage or 0) or nil, outcome == 'crit')
    return t
end

-- Healing done by a party member on a party member (or, for a drain, on themselves).
local function tally_heal(actor_id, actor_name, source, name, to_id, amount)
    local who = to_id == actor_id and actor_name or nil
    if not who then
        local mob = windower.ffxi.get_mob_by_id(to_id)
        who = mob and mob.name or tostring(to_id)
    end
    tally_count(tally_record('party_heal', actor_id, actor_name, nil, source, name, who), amount or 0)
end

-- The name of your own enspell, if one is up: the game's "additional effect" message doesn't say.
local function my_enspell()
    local player = windower.ffxi.get_player()
    for _, id in ipairs(player and player.buffs or {}) do
        local buff = res.buffs[id]
        if buff and buff.en and buff.en:match('^En%l') then return buff.en end
    end
end

-- Skillchain and additional-effect damage riding on a hit, weapon skill or spell.
local function tally_added(actor_id, actor_name, mob, action)
    if not action.has_add_effect then return end
    local msg, amount = action.add_effect_message, action.add_effect_param or 0
    if MSG_SKILLCHAIN[msg] then
        tally_add(actor_id, actor_name, mob, 'skillchain', 'hit', amount, SKILLCHAIN_NAMES[msg])
    elseif MSG_SKILLCHAIN_HEAL[msg] then
        tally_add(actor_id, actor_name, mob, 'skillchain', 'hit', -amount, SKILLCHAIN_NAMES[msg])   -- it absorbed the element
    elseif MSG_ADDED_DAMAGE[msg] then
        local name = (msg == 161 and 'Drain') or (actor_id == state.me_id and my_enspell()) or 'Unclassified'
        tally_add(actor_id, actor_name, mob, 'added', 'hit', amount, name)
        if msg == 161 then tally_heal(actor_id, actor_name, 'drain', 'Added Effect', actor_id, amount) end
    end
end

tally_flush = function(force)
    local now = socket.gettime()
    if not force and now < (state.tally_next or 0) then return end
    state.tally_next = now + (rules.nums.tally_seconds or TALLY_SECONDS)
    for key, t in pairs(state.tally) do
        state.tally[key] = nil
        local mob = t.target_id and windower.ffxi.get_mob_by_id(t.target_id)
        local detail = ('source=%s;swings=%d;hits=%d;best=%d;seconds=%d'):format(t.source, t.swings, t.hits, t.best,
                                                                               math.floor(t.last - t.first + 0.5))
        if t.rounds > 0 then detail = detail .. ';rounds=' .. t.rounds end
        local outcomes = {}
        for outcome in pairs(t.outcomes) do outcomes[#outcomes + 1] = outcome end
        table.sort(outcomes)
        for _, outcome in ipairs(outcomes) do detail = detail .. ';' .. outcome .. '=' .. t.outcomes[outcome] end
        if t.name then detail = detail .. ';name=' .. t.name:gsub('[;=,]', ' ') end
        if t.to then detail = detail .. ';to=' .. t.to:gsub('[;=,]', ' ') end
        emit({ t = t.last, zone = t.zone, kind = t.row_kind or (t.source == 'melee' and 'party_melee' or 'party_damage'),
               actor = t.actor, actor_id = t.actor_id, is_me = (t.actor_id == state.me_id) and 1 or 0,
               target = t.target, target_id = t.target_id, target_hpp = mob and mob.name == t.target and mob.hpp or nil,
               damage = t.damage, crit = t.crits, detail = detail })
    end
end

-------------------------------------------------------------------------------
-- Debuff tags on monsters
--
-- Each debuff is a tag with a label that keeps what affects its potency: the spell tier
-- ("Distract III"), modifiers ("+Saboteur", "+Bolster"), and daze levels ("Box Step lv3").
-- Potencies are not assumed; the server works out each tag's effect from the data later.
-------------------------------------------------------------------------------

local STEP_DAZE = { ['Quick Step'] = 'Lethargic Daze', ['Box Step'] = 'Sluggish Daze',
                    ['Stutter Step'] = 'Weakened Daze', ['Feather Step'] = 'Bewildered Daze' }
local DAZE_STEP = {}
for step, daze in pairs(STEP_DAZE) do DAZE_STEP[daze] = step end
local STEP_SECONDS = 60          -- daze lasts about a minute unless refreshed
local LIGHT_SHOT_SECONDS = 300   -- cleared earlier when Dia wears off
local INDI_SECONDS = 180
-- Dia reports as damage ("takes N points of damage"), not "is afflicted with", so tag it from
-- the spell itself. Durations are base values; a wear-off message clears it earlier.
local DOT_SECONDS = { ['Dia'] = 60, ['Dia II'] = 120, ['Dia III'] = 180, ['Diaga'] = 60 }
local DAMAGE_MESSAGES = { [2] = true, [252] = true, [264] = true }
local TRACKED_JA = { Saboteur = 60, Bolster = 180, ['Blaze of Glory'] = 60, Entrust = 60,
                     ['Ecliptic Attrition'] = 60 }
bind_rule('maps:dot_seconds', DOT_SECONDS)
bind_rule('maps:ja_seconds', TRACKED_JA)

local function recent(actor_id, ability)
    local used = state.recent_ja[actor_id] and state.recent_ja[actor_id][ability]
    return used and socket.gettime() - used <= (TRACKED_JA[ability] or 60)
end

local function consume(actor_id, ability)
    if state.recent_ja[actor_id] then state.recent_ja[actor_id][ability] = nil end
end

-- named.id(name): a buff's id by English name (res.buffs is keyed by id).
-- named.geo(name): the same, for the one a Geomancer's spell gives. Two buffs are called Attack
-- Boost (91, and 549 from Geomancy), and Geomancy's always has the higher id.
-- named.landed(id, name, label): a party member's buff landed on you: a row with who cast it, so the
-- server knows who the bard, corsair and geomancer are.
-- named.add(id, label): remembers what a buff on you really is. A new one replaces an older one of
-- the same spell (a recast, or a roll's new number after Double-Up).
local named = { ids = {} }
function named.id(name)
    if named.ids[name] == nil then
        named.ids[name] = false
        for id, buff in pairs(res.buffs) do
            if buff.en == name then named.ids[name] = id break end
        end
    end
    return named.ids[name] or nil
end

function named.geo(name)
    local key = 'geo ' .. name
    if named.ids[key] == nil then
        named.ids[key] = false
        for id, buff in pairs(res.buffs) do
            if buff.en == name and id > (named.ids[key] or 0) then named.ids[key] = id end
        end
    end
    return named.ids[key] or nil
end

-- Each party member's job, from the packets the party list is drawn from. Kept until the next thing
-- someone in the party does, then logged once each: a row written while you're zoning would
-- carry the wrong zone and split the run.
named.jobs, named.people, named.unsent = {}, {}, {}
function named.party_packet(data)
    local packet = packets.parse('incoming', data)
    local id, job = packet and packet.ID, packet and packet['Main job']
    if not id then return end
    if packet.Name and packet.Name ~= '' then named.people[id] = packet.Name end
    local short = job and job > 0 and res.jobs and res.jobs[job] and res.jobs[job].ens
    if short and named.jobs[id] ~= short then
        named.jobs[id], named.unsent[id] = short, true
    end
end

function named.add(id, label)
    if not id then return end
    local key = label:match('^[^+]*'):gsub(' %d+$', '')
    local names = state.my_buff_names[id] or {}
    for i = #names, 1, -1 do
        if names[i]:match('^[^+]*'):gsub(' %d+$', '') == key then table.remove(names, i) end
    end
    table.insert(names, 1, label)
    while #names > 4 do table.remove(names) end
    state.my_buff_names[id] = names
end

local function tag_labels(mob_id)
    local now = socket.gettime()
    local labels = {}
    local tags = state.mob_tags[mob_id]
    if tags then
        for key, tag in pairs(tags) do
            if tag.expires and tag.expires < now then
                tags[key] = nil
            else
                labels[#labels + 1] = tag.label
            end
        end
    end
    for key, aura in pairs(state.auras) do
        if aura.expires < now then state.auras[key] = nil else labels[#labels + 1] = aura.label end
    end
    table.sort(labels)
    return table.concat(labels, ';')
end

-- Gear sets. Every row of yours says which set it was made in: 'gear' is a short signature of
-- the sixteen equipped items. The first swing or weapon skill in a set also writes one
-- 'gearset' row naming its pieces and an 'item' row for each piece not described yet this
-- session, with the game's own text for it (the server reads damage limit and the like from
-- that, as it does for food).
--
-- What's worn is followed from the equip packets going out, not read when the damage shows.
-- GearSwap wraps an action in swaps: it sends the weapon skill set, then the weapon skill, then
-- the next set, one after another, so by the time the result comes back you're out of the set
-- that made it. The set a weapon skill is stamped with is the one worn at its own packet, in
-- the order the packets left. Other addons' injected packets are seen here like the game's own.
local EQUIP_SLOTS = { 'main', 'sub', 'range', 'ammo', 'head', 'neck', 'left_ear', 'right_ear', 'body',
                      'hands', 'left_ring', 'right_ring', 'back', 'waist', 'legs', 'feet' }
local GEAR_KINDS = { melee = true, melee_miss = true, ws = true, ws_miss = true, ranged = true, ranged_miss = true }
local GEAR_TEXT = bind_rule('maps:gear_text', { pdl = 'Physical damage limit ?%+(%d+)%%' })
local GEAR_CONDITIONS = bind_rule('names:gear_conditions', { Aftermath = true, Pet = true })
local gear_cache = { t = 0 }
local gear_known = {}   -- [signature] = the set (its item ids), for describing it later
local gear_pdl = {}     -- [signature] = damage limit the set's item text lists
-- The game's slot numbers, as equip packets give them.
local SLOT_BY_ID = { [0] = 'main', 'sub', 'range', 'ammo', 'head', 'body', 'hands', 'legs', 'feet', 'neck', 'waist',
                     'left_ear', 'right_ear', 'left_ring', 'right_ring', 'back' }
local WORN_SETTLE = 3   -- seconds without an equip packet before the client's own view is trusted again
local worn = { slots = {}, synced = 0, changed = 0 }   -- slots[slot] = { bag, index }

-- Takes what's worn from the client. Its view lags the packets, so this is only done once
-- nothing has been sent for a while; it also picks up changes that never were a packet from
-- here (a zone, the server taking something off).
local function worn_sync(now)
    local equipment = windower.ffxi.get_items('equipment') or {}
    for _, slot in ipairs(EQUIP_SLOTS) do
        worn.slots[slot] = { bag = equipment[slot .. '_bag'] or 0, index = equipment[slot] or 0 }
    end
    worn.synced = now
end

-- One slot of an equip packet on its way out.
local function worn_set(slot_id, bag, index)
    local slot = SLOT_BY_ID[slot_id]
    if not slot then return end
    worn.slots[slot] = { bag = bag or 0, index = index or 0 }
    worn.changed = socket.gettime()
    gear_cache = { t = 0 }
end

local function gear_now()
    local now = socket.gettime()
    if gear_cache.sig and now - gear_cache.t < 0.1 then return gear_cache end
    if worn.synced == 0 or (now - worn.changed > WORN_SETTLE and now - worn.synced > WORN_SETTLE) then worn_sync(now) end
    local ids, h1, h2 = {}, 7, 11
    for i, slot in ipairs(EQUIP_SLOTS) do
        local at = worn.slots[slot]
        local item = at and at.index ~= 0 and windower.ffxi.get_items(at.bag, at.index)
        local id = item and item.id or 0
        ids[i] = id
        h1 = (h1 * 31 + id) % 2147483647
        h2 = (h2 * 131 + id + i) % 1000000007
    end
    gear_cache = { t = now, ids = ids, sig = ('%08x%04x'):format(h1, h2 % 65536) }
    gear_known[gear_cache.sig] = gear_cache
    return gear_cache
end

local function item_text(id)
    local ok, text = pcall(function() return res.item_descriptions[id].en end)
    return ok and text or ''
end

-- Damage limit an item's text gives its wearer. A line that opens a condition ("Aftermath:",
-- "Pet:", "Domain Invasion:") ends it: what follows isn't always on, or isn't yours.
local function listed_pdl(text)
    local total = 0
    for line in (text or ''):gmatch('[^\r\n]+') do
        local word = line:match('^%s*([%a ]-)%s*[:(]')
        if word and GEAR_CONDITIONS[word] then break end
        local amount = GEAR_TEXT.pdl and line:match(GEAR_TEXT.pdl)
        if amount then total = total + tonumber(amount) end
    end
    return total
end

local function set_pdl(gear)
    if not gear_pdl[gear.sig] then
        local total = 0
        for _, id in ipairs(gear.ids) do
            if id ~= 0 then total = total + listed_pdl(item_text(id)) end
        end
        gear_pdl[gear.sig] = total
    end
    return gear_pdl[gear.sig]
end

local function base_row(kind, actor_id, actor_name, mob)
    local row = {
        t = socket.gettime(),
        zone = zone_name(),
        kind = kind,
        actor = actor_name,
        actor_id = actor_id,
        is_me = (actor_id == state.me_id) and 1 or 0,
        target = mob and mob.name or nil,
        target_id = mob and mob.id or nil,
        target_hpp = mob and mob.hpp or nil,
        mob_status = mob and tag_labels(mob.id) or nil,
        flags = names_from_set(state.flags),
    }
    if row.is_me == 1 then
        local ctx = player_context()
        row.job = ctx.job
        row.buffs = ctx.buffs
        row.attack = state.attack
        row.accuracy = state.accuracy
        row.acc_sub = state.acc_sub
        row.weapon = state.weapon
        row.main_weapon, row.main_dmg = state.main_weapon, state.main_dmg
        row.sub_weapon, row.sub_dmg = state.sub_weapon, state.sub_dmg
        row.gear = gear_now().sig
    end
    return row
end

function named.landed(actor_id, actor_name, label)
    local row = base_row('party_buff', actor_id, actor_name, nil)
    row.detail = label
    emit(row)
end

function named.send_jobs()
    local present = {}
    for key, member in pairs(windower.ffxi.get_party() or {}) do
        if type(member) == 'table' and type(key) == 'string' and key:match('^p%d$') and member.name then
            present[member.name] = true
            if member.mob then named.people[member.mob.id] = member.name end
        end
    end
    local unsent = named.unsent
    named.unsent = {}
    for id in pairs(unsent) do
        local name = named.people[id]
        if name and present[name] then
            local row = base_row('party_job', id, name, nil)
            row.detail = named.jobs[id]
            emit(row)
        else
            named.jobs[id] = nil   -- in the alliance, or gone: told again if they join
        end
    end
end

after_emit = function(row)
    if row.is_me ~= 1 or not GEAR_KINDS[row.kind] or not row.gear or state.gear_seen[row.gear] then return end
    local gear = gear_known[row.gear]
    if not gear then return end
    state.gear_seen[row.gear] = true
    local pieces = {}
    for i, slot in ipairs(EQUIP_SLOTS) do
        local id = gear.ids[i]
        if id ~= 0 then
            local item = res.items[id]
            local name = item and item.en or tostring(id)
            pieces[#pieces + 1] = slot .. '=' .. name
            if not state.items_seen[id] then
                state.items_seen[id] = true
                local described = base_row('item', row.actor_id, row.actor, nil)
                described.detail = name .. '|' .. (item_text(id):gsub('[\r\n]+', ' / '):gsub('|', ' '))
                emit(described)
            end
        end
    end
    local set = base_row('gearset', row.actor_id, row.actor, nil)
    set.detail = row.gear .. '|' .. table.concat(pieces, ';')
    emit(set)
end

-- Returns status name and whether it was applied (true) or removed (false).
local function status_change(message_id, param)
    local message = message_id and res.action_messages[message_id]
    if not message or not message.en or not message.en:find('${status}', 1, true) then return nil end
    local buff = res.buffs[param]
    if not buff then return nil end
    local text = message.en:lower()
    if text:find('no longer', 1, true) or text:find('wears off', 1, true)
        or text:find('dispel', 1, true) or text:find('remove', 1, true) or text:find('disappear', 1, true) then
        return buff.en, false
    end
    return buff.en, true
end

local function set_tag(mob, key, label, expires, actor_id, actor_name, source)
    local tags = state.mob_tags[mob.id]
    if not tags then
        tags = {}
        state.mob_tags[mob.id] = tags
    end
    local old = tags[key]
    tags[key] = { label = label, expires = expires }
    if old and old.label == label then return end   -- refresh only
    local row = base_row('status_on', actor_id, actor_name, mob)
    row.detail = (source and source ~= label) and (label .. ' <- ' .. source) or label
    emit(row)
end

local function clear_tag(mob_id, key, actor_id)
    local tags = state.mob_tags[mob_id]
    local old = tags and tags[key]
    if not old then return end
    tags[key] = nil
    if key == 'status:Dia' then tags['ja:Light Shot'] = nil end   -- Light Shot rides on Dia
    local mob = windower.ffxi.get_mob_by_id(mob_id)
    local row = base_row('status_off', actor_id, '', mob)
    row.detail = old.label
    emit(row)
end

local function status_key(status)
    local daze = status:match('^(.-) %d+$') or status
    if DAZE_STEP[daze] then return 'step:' .. DAZE_STEP[daze], DAZE_STEP[daze], tonumber(status:match(' (%d+)$')) end
    return 'status:' .. status
end

-- A status landed on (or was removed from) a monster as the result of `source`.
local function apply_status(mob, status, applied, actor_id, actor_name, source, param)
    local key, step, level = status_key(status)
    if not applied then return clear_tag(mob.id, key, actor_id) end
    if step then
        local tags = state.mob_tags[mob.id]
        local previous = tags and tags[key] and tonumber(tags[key].label:match('lv(%d+)$'))
        level = level or ((param and param >= 1 and param <= 10) and param) or ((previous or 0) + 1)
        return set_tag(mob, key, step .. ' lv' .. level, socket.gettime() + STEP_SECONDS, actor_id, actor_name, source)
    end
    local label = source or status
    if res.spells and source and recent(actor_id, 'Saboteur') then
        label = label .. '+Saboteur'
        consume(actor_id, 'Saboteur')
    end
    set_tag(mob, key, label, nil, actor_id, actor_name, source)
end

local function wall_features(mob_id, ws_name)
    local history = state.ws_history[mob_id] or {}
    local same, distinct, seen = 0, 0, {}
    local first = math.max(1, #history - WALL_WINDOW + 1)
    for i = first, #history do
        local name = history[i]
        if name == ws_name then same = same + 1 end
        if not seen[name] then
            seen[name] = true
            distinct = distinct + 1
        end
    end
    return same, distinct
end

local function remember_ws(mob_id, ws_name)
    local history = state.ws_history[mob_id]
    if not history then
        history = {}
        state.ws_history[mob_id] = history
    end
    history[#history + 1] = ws_name
    while #history > WALL_WINDOW * 2 do table.remove(history, 1) end
end

-------------------------------------------------------------------------------
-- Action handling
-------------------------------------------------------------------------------

-- A party member's TP when they weapon skill. The party list is the only place it shows, and it
-- lags, so the highest TP seen since their last weapon skill is used. Readings are ignored for
-- a few seconds after one, while the list still shows the TP they just spent.
local function party_tp_tick(now)
    local party = windower.ffxi.get_party() or {}
    for key, member in pairs(party) do
        if type(member) == 'table' and type(key) == 'string' and key:match('^[pa]%d+$') and member.mob and member.tp then
            local id = member.mob.id
            if id ~= state.me_id and now >= (state.tp_hold[id] or 0) and member.tp > (state.tp_peak[id] or 0) then
                state.tp_peak[id] = member.tp
            end
        end
    end
end

party_tp_used = function(actor_id)
    local peak = state.tp_peak[actor_id]
    state.tp_peak[actor_id] = nil
    state.tp_hold[actor_id] = socket.gettime() + 3
    if peak and peak >= 1000 then return math.min(peak, 3000) end
end

local function ability_name(category, param)
    if category == CAT_SPELL then
        local spell = res.spells[param]
        return spell and spell.en
    end
    local ability = res.job_abilities[param]
    return ability and ability.en
end

-- Adds up the damage in one action packet on monsters, under the given player and source.
local function tally_actions(act, actor_id, actor_name, source, name)
    for _, target in ipairs(act.targets or {}) do
        local mob = monster_target(target.id)
        if not mob and state.party[target.id] then
            -- A cure, a waltz, anything that restores a party member's HP. The game reports what was
            -- actually restored, not what the spell could have done.
            for _, action in ipairs(target.actions or {}) do
                if MSG_HEAL[action.message] then
                    tally_heal(actor_id, actor_name, source, name, target.id, action.param)
                end
            end
        end
        if mob then
            for _, action in ipairs(target.actions or {}) do
                if MSG_DAMAGE[action.message] then
                    tally_add(actor_id, actor_name, mob, source, 'hit', action.param, name)
                end
                if MSG_DRAIN[action.message] then
                    tally_heal(actor_id, actor_name, 'drain', name, actor_id, action.param)
                end
                tally_added(actor_id, actor_name, mob, action)
            end
        end
    end
end

-- A monster's action on the party: what each member took, and what they avoided and how.
local function tally_taken(act, mob)
    local category = act.category
    local source = (category == CAT_MELEE or category == CAT_RANGED) and 'melee' or (category == CAT_SPELL and 'magic' or 'ability')
    local name
    if category == CAT_SPELL then
        name = res.spells[act.param] and res.spells[act.param].en
    elseif category == CAT_MOB_SKILL then
        name = res.monster_abilities and res.monster_abilities[act.param] and res.monster_abilities[act.param].en
    elseif category == CAT_WS then
        name = res.weapon_skills[act.param] and res.weapon_skills[act.param].en
    end
    for _, target in ipairs(act.targets or {}) do
        if state.party[target.id] then
            local victim = windower.ffxi.get_mob_by_id(target.id)
            local victim_name = victim and victim.name or tostring(target.id)
            for _, action in ipairs(target.actions or {}) do
                local msg = action.message
                local outcome, damage = TAKEN_OUTCOME[msg], nil
                if MSG_DAMAGE[msg] then
                    damage = action.param or 0
                    -- A shield block still lets some damage through; the packet's reaction says it was one.
                    local blocked = action.reaction and math.floor(action.reaction / 4) % 2 == 1
                    outcome = blocked and 'blocked' or 'hit'
                end
                if outcome then
                    local t = tally_record('party_taken', target.id, victim_name, mob, source, name)
                    tally_count(t, damage, msg == MSG_MELEE_CRIT)
                    if outcome ~= 'hit' then t.outcomes[outcome] = (t.outcomes[outcome] or 0) + 1 end
                end
            end
        end
    end
end

local function handle_action(act)
    refresh_party(false)
    local actor_id = act.actor_id
    local is_me = actor_id == state.me_id
    local category = act.category
    if category == CAT_ITEM then
        if is_me then state.item_used = { id = act.param, t = socket.gettime() } end
        return
    end

    -- A party member's pet: everything it does is totalled under its owner.
    local owner_id = state.pets[actor_id]
    if owner_id then
        if owner_id ~= state.me_id and not settings.log_party then return end
        local owner = windower.ffxi.get_mob_by_id(owner_id)
        tally_actions(act, owner_id, owner and owner.name or tostring(owner_id), 'pet')
        return
    end
    if not is_me and not state.party[actor_id] then
        local attacker = monster_target(actor_id)
        if not attacker then return end
        -- Its buffs on itself (an Apollyon Crawler's Cocoon gives it Defense Boost) are kept with
        -- its debuffs, so the server can set aside hits made while its DEF or EVA was raised. They
        -- end when the game says they wore off or were dispelled, or after 5 minutes if that was missed.
        for _, target in ipairs(act.targets or {}) do
            if target.id == attacker.id then
                local source = category == CAT_MOB_SKILL and res.monster_abilities and res.monster_abilities[act.param]
                    or category == CAT_SPELL and res.spells[act.param] or nil
                for _, action in ipairs(target.actions or {}) do
                    local status, applied = status_change(action.message, action.param)
                    if status and applied then
                        set_tag(attacker, status_key(status), status, socket.gettime() + 300, attacker.id, attacker.name,
                                source and source.en)
                    end
                end
            end
        end
        if settings.log_party then tally_taken(act, attacker) end
        return
    end
    if not is_me and not settings.log_party then return end
    if next(named.unsent) then named.send_jobs() end

    local actor = windower.ffxi.get_mob_by_id(actor_id)
    local actor_name = actor and actor.name or tostring(actor_id)
    if category ~= CAT_WS and category ~= CAT_MELEE and category ~= CAT_RANGED then
        -- Spells, abilities, steps, trust and rune moves: their damage is only totalled.
        tally_actions(act, actor_id, actor_name, category == CAT_SPELL and 'magic' or 'ability',
                      (category == CAT_SPELL or category == CAT_JA or category == CAT_STEP) and ability_name(category, act.param) or nil)
    end

    if category == CAT_WS then
        local ws = res.weapon_skills[act.param]
        if not ws then
            tally_actions(act, actor_id, actor_name, 'ability')
            return
        end
        local tp, made_in
        if is_me and state.pending_ws and state.pending_ws.ws_id == act.param
            and socket.gettime() - state.pending_ws.t < 8 then
            tp = state.pending_ws.tp
            made_in = state.pending_ws.gear   -- the set worn when the weapon skill's packet left
        elseif not is_me then
            tp = party_tp_used(actor_id)
        end
        if is_me then
            state.pending_ws = nil
            if state.attack and not MAGIC_WS[ws.en] then
                state.last_ws = { name = ws.en, attack = state.attack, t = socket.gettime(), pdl = set_pdl(made_in or gear_now()) }
            end
        end
        local remembered = {}
        for _, target in ipairs(act.targets) do
            local mob = monster_target(target.id)
            local action = mob and target.actions and target.actions[1]
            if action then
                local msg = action.message
                local kind = (msg == MSG_WS_HIT or msg == MSG_WS_AOE) and 'ws'
                    or (msg == MSG_WS_MISS and 'ws_miss') or 'ws_other'
                local same, distinct = wall_features(mob.id, ws.en)
                local row = base_row(kind, actor_id, actor_name, mob)
                row.ws = ws.en
                row.damage = action.param
                row.msg = msg
                row.tp = tp
                if made_in then row.gear = made_in.sig end
                row.wall_same = same
                row.wall_distinct = distinct
                emit(row)
                tally_added(actor_id, actor_name, mob, action)
                if not remembered[mob.id] then
                    remember_ws(mob.id, ws.en)
                    remembered[mob.id] = true
                end
            end
        end
        return
    end

    if category == CAT_MELEE or category == CAT_RANGED then
        if category == CAT_MELEE and not settings.log_melee then return end
        if not is_me then
            -- Party members' swings are only totalled, never logged one by one.
            local counted = false
            for _, target in ipairs(act.targets) do
                local mob = monster_target(target.id)
                if mob then
                    for _, action in ipairs(target.actions or {}) do
                        local msg = action.message
                        local outcome
                        if category == CAT_MELEE then
                            outcome = (msg == MSG_MELEE_HIT and 'hit') or (msg == MSG_MELEE_CRIT and 'crit')
                                or (msg == MSG_MELEE_MISS and 'miss') or nil
                        else
                            outcome = MSG_RANGED[msg]
                        end
                        if outcome then
                            local total = tally_add(actor_id, actor_name, mob, 'melee', outcome, action.param)
                            if not counted then   -- one packet is one attack round, however many swings it holds
                                total.rounds = total.rounds + 1
                                counted = true
                            end
                        end
                        tally_added(actor_id, actor_name, mob, action)
                    end
                end
            end
            return
        end
        local me_now = windower.ffxi.get_player()
        local my_tp = me_now and me_now.vitals and me_now.vitals.tp or nil
        for _, target in ipairs(act.targets) do
            local mob = monster_target(target.id)
            if mob then
                levels.check(mob)   -- engaged now: where the run sets the level, /check it once
                for _, action in ipairs(target.actions or {}) do
                    local msg = action.message
                    local kind, crit
                    if category == CAT_MELEE then
                        if msg == MSG_MELEE_HIT or msg == MSG_MELEE_CRIT then
                            kind, crit = 'melee', (msg == MSG_MELEE_CRIT) and 1 or 0
                        elseif msg == MSG_MELEE_MISS then
                            kind, crit = 'melee_miss', 0
                        end
                    else
                        local outcome = MSG_RANGED[msg]
                        if outcome then
                            kind = outcome == 'miss' and 'ranged_miss' or 'ranged'
                            crit = (outcome == 'crit') and 1 or 0
                        end
                    end
                    if kind then
                        local row = base_row(kind, actor_id, actor_name, mob)
                        row.damage = action.param
                        row.crit = crit
                        row.hand = action.animation
                        row.msg = msg
                        row.tp = my_tp   -- your TP as the round landed: the server reads TP gained per hit from it
                        emit(row)
                    end
                    tally_added(actor_id, actor_name, mob, action)
                end
            end
        end
        return
    end

    if category == CAT_SPELL or category == CAT_JA or category == CAT_STEP then
        local name = ability_name(category, act.param) or ('#' .. tostring(act.param))
        local now = socket.gettime()
        if category ~= CAT_SPELL and TRACKED_JA[name] then
            state.recent_ja[actor_id] = state.recent_ja[actor_id] or {}
            state.recent_ja[actor_id][name] = now
            local geo = state.geo[actor_id]
            local fury = state.fury[actor_id]
            if fury and name == 'Ecliptic Attrition' then   -- strengthens the Geo-Fury already out
                state.fury[actor_id] = fury .. '+EA'
                local names = state.my_buff_names[named.geo('Attack Boost')] or {}
                for i, label in ipairs(names) do if label == fury then names[i] = fury .. '+EA' end end
            end
            if geo and (name == 'Ecliptic Attrition' or name == 'Bolster') then
                geo.label = geo.label .. (name == 'Bolster' and '+Bolster' or '+EA')
                local mob = geo.mob_id and windower.ffxi.get_mob_by_id(geo.mob_id)
                if mob then set_tag(mob, 'geo:' .. actor_id, geo.label, nil, actor_id, actor_name, name) end
            end
        end
        if category == CAT_SPELL and name:find('^Indi%-') and (name:find('Frailty') or name:find('Torpor')
            or name:find('Malaise') or name:find('Languor') or name:find('Wilt') or name:find('Slip')) then
            local label = name .. (recent(actor_id, 'Entrust') and '+Entrust' or '')
            state.auras['indi:' .. actor_id] = { label = label, expires = now + INDI_SECONDS }
        end
        local me = windower.ffxi.get_player()
        local spell = category == CAT_SPELL and res.spells[act.param]
        if spell and spell.type == 'BardSong' then
            -- Soul Voice doubles every song cast while it's up; Marcato makes the next one 1.5x.
            local label = name .. (recent(actor_id, 'Soul Voice') and '+SV' or recent(actor_id, 'Marcato') and '+Marcato' or '')
            for _, target in ipairs(act.targets) do
                if me and target.id == me.id then
                    for _, action in ipairs(target.actions or {}) do
                        local status, applied = status_change(action.message, action.param)
                        if status and applied then
                            named.add(action.param, label)
                            named.landed(actor_id, actor_name, label)
                        end
                    end
                end
            end
            consume(actor_id, 'Marcato')
        elseif category == CAT_JA and (name:find(' Roll$') or name == 'Double-Up') then
            -- A roll's number is the action's param. Crooked Cards strengthens the roll it's used on,
            -- and stays with it through Double-Up.
            local roll = name == 'Double-Up' and state.last_roll[actor_id]
                or { name = name, cc = recent(actor_id, 'Crooked Cards') and '+CC' or '' }
            if name ~= 'Double-Up' then
                state.last_roll[actor_id] = roll
                consume(actor_id, 'Crooked Cards')
            end
            for _, target in ipairs(act.targets) do
                if roll and me and target.id == me.id then
                    local total = target.actions and target.actions[1] and target.actions[1].param
                    if total and total >= 1 and total <= 11 then
                        named.add(named.id(roll.name), ('%s %d%s'):format(roll.name, total, roll.cc))
                        if name ~= 'Double-Up' then named.landed(actor_id, actor_name, roll.name) end
                    end
                end
            end
        elseif spell and (name == 'Geo-Fury' or name == 'Indi-Fury') then
            -- Fury shows on you as Attack Boost. Bolster doubles it; Blaze of Glory and Ecliptic
            -- Attrition strengthen a Geo- bubble; an Entrusted Indi- gets neither.
            local entrusted = name == 'Indi-Fury' and recent(actor_id, 'Entrust')
            local label = name .. (entrusted and '+Entrust' or '')
            if not entrusted then
                label = label .. (recent(actor_id, 'Bolster') and '+Bolster' or '')
                if name == 'Geo-Fury' then
                    label = label .. (recent(actor_id, 'Blaze of Glory') and '+BoG' or '')
                    state.fury[actor_id] = label
                end
            end
            named.add(named.geo('Attack Boost'), label)
            named.landed(actor_id, actor_name, label)
        elseif spell and me then
            -- Haste II, Flurry II, Refresh III...: the game shows the buff by its plain name (Haste),
            -- so it's named after the spell that put it on you (a plain Haste after a Haste II names it
            -- back). Only a spell named after the buff itself, so an unrelated spell (Erratic
            -- Flutter) doesn't rename it.
            for _, target in ipairs(act.targets) do
                if target.id == me.id then
                    for _, action in ipairs(target.actions or {}) do
                        local status, applied = status_change(action.message, action.param)
                        if status and applied and (name == status or name:sub(1, #status + 1) == status .. ' ') then
                            named.add(action.param, name)
                        end
                    end
                end
            end
        end
        for _, target in ipairs(act.targets) do
            local mob = monster_target(target.id)
            if mob and category == CAT_SPELL and name:find('^Geo%-') then
                local mods = (recent(actor_id, 'Bolster') and '+Bolster' or '')
                    .. (recent(actor_id, 'Blaze of Glory') and '+BoG' or '')
                consume(actor_id, 'Blaze of Glory')
                local old = state.geo[actor_id]
                if old and old.mob_id then clear_tag(old.mob_id, 'geo:' .. actor_id, actor_id) end
                state.geo[actor_id] = { spell = name, mob_id = mob.id, label = name .. mods, t = now, seen = false }
                set_tag(mob, 'geo:' .. actor_id, name .. mods, nil, actor_id, actor_name, 'luopan')
            end
            if mob then
                for _, action in ipairs(target.actions or {}) do
                    local status, applied = status_change(action.message, action.param)
                    local row = base_row('party_action', actor_id, actor_name, mob)
                    row.detail = name
                    row.msg = action.message
                    if not status then row.damage = action.param end
                    emit(row)
                    if status then
                        apply_status(mob, status, applied, actor_id, actor_name, name, action.param)
                    elseif category == CAT_SPELL and DOT_SECONDS[name] and DAMAGE_MESSAGES[action.message] then
                        set_tag(mob, 'status:Dia', name, now + DOT_SECONDS[name], actor_id, actor_name, name)
                    elseif category == CAT_STEP and STEP_DAZE[name] and action.param >= 1 and action.param <= 10 then
                        apply_status(mob, STEP_DAZE[name], true, actor_id, actor_name, name, action.param)
                    elseif name == 'Light Shot' and action.message ~= MSG_MELEE_MISS then
                        set_tag(mob, 'ja:Light Shot', 'Light Shot', now + LIGHT_SHOT_SECONDS, actor_id, actor_name, name)
                    end
                    if action.has_add_effect then
                        status, applied = status_change(action.add_effect_message, action.add_effect_param)
                        if status then apply_status(mob, status, applied, actor_id, actor_name, name) end
                    end
                end
            end
        end
    end
end

-- A monster's level, from /check. In Temenos and Apollyon the run picks it, and the monsters' stats
-- with it, so their numbers are kept apart by level ("Temenos Euvhi [lv135]"). Before it's
-- engaged a monster there checks as 150 whatever was picked, so one is /checked again
-- automatically once you've engaged it (with autocheck on).
levels.first_msg, levels.last_msg = 170, 178   -- "... seems like a decent challenge" and the rest; param = level
levels.gauge_msg = 249                          -- "...'s strength is impossible to gauge!"
levels.reply_wait = 4                           -- seconds a /check's reply is waited for
levels.asked = nil                              -- when a /check was sent there, until its reply is read
function levels.zone()
    local zone = zone_name()
    return zone:find('^Temenos') ~= nil or zone:find('^Apollyon') ~= nil
end

function levels.note(target_id, level)
    if not levels.zone() or not level or level < 1 or level > 999 then return end
    local mob = windower.ffxi.get_mob_by_id(target_id)
    if not mob or not mob.is_npc then return end
    state.mob_level[mob.id] = level
    local player = windower.ffxi.get_player()
    local row = base_row('mob_level', state.me_id, player and player.name or '', mob)
    row.detail = tostring(level)
    emit(row)
    return mob
end

-- A /check sent in Temenos or Apollyon (typed or automatic): its reply is waited for, and if
-- none is read as a level, chat says what came instead, so a /check is never silently lost.
function levels.ask()
    if levels.zone() then levels.asked = socket.gettime() end
end

function levels.tick()
    if levels.asked and socket.gettime() - levels.asked > levels.reply_wait then
        levels.asked = nil
        windower.add_to_chat(207, ("SortieLog: no reply to that /check reached the addon in %ds, so no level was read (zone %s)")
            :format(levels.reply_wait, zone_name()))
    end
end

-- The /check request itself (outgoing 0x0DD), typed or automatic: it names what was checked.
-- A plain /check (type 0) of a monster waits for its reply; one that went to you instead (the
-- game answers with your own item level) says so, since that's no level for the monster.
function levels.sent(data)
    if not levels.zone() then return end
    local packet = packets.parse('outgoing', data)
    local kind = packet and packet['Check Type']
    if not packet or (kind and kind ~= 0) then return end   -- /checkname, /checkparam
    local mob = packet.Target and windower.ffxi.get_mob_by_id(packet.Target)
    if mob and mob.is_npc then
        levels.asked = socket.gettime()
    elseif mob and kind == 0 then   -- only when the type was read: /checkparam <me> goes to you too
        levels.asked = nil
        windower.add_to_chat(207, ("SortieLog: that /check went to %s, not a monster, so no level was read. Target the monster first, or use /check <t> while engaged.")
            :format(mob.id == state.me_id and (mob.name .. ' (you)') or mob.name))
    end
end

-- A /check's reply (0x029), yours or the automatic one, read from the packet itself. Its message
-- number can carry a flag in the top bit, which is dropped before comparing; the monster is the
-- reply's target. Says in chat what it read, or what it got when it couldn't read a level.
function levels.packet(data)
    if not levels.zone() then return end
    local packet = packets.parse('incoming', data)
    local message = packet and packet.Message and packet.Message % 0x8000
    if not message or not ((message >= levels.first_msg and message <= levels.last_msg) or message == levels.gauge_msg) then
        -- Not a level message. Right after a /check, one between you and a monster is likely its reply.
        if levels.asked and message and (packet.Actor == state.me_id or packet.Target == state.me_id) then
            local other = windower.ffxi.get_mob_by_id(packet.Actor == state.me_id and packet.Target or packet.Actor)
            if other and other.is_npc then
                levels.asked = nil
                windower.add_to_chat(207, ("SortieLog: that /check's reply was message %d on %s, which isn't one a level is read from (params %s / %s)")
                    :format(packet.Message, other.name, tostring(packet['Param 1']), tostring(packet['Param 2'])))
            end
        end
        return
    end
    levels.asked = nil
    local mob
    for _, id in ipairs({ packet.Target or 0, packet.Actor or 0 }) do
        local found = id ~= 0 and windower.ffxi.get_mob_by_id(id)
        if found and found.is_npc then mob = found break end
    end
    local level = packet['Param 1']
    local noted = mob and levels.note(mob.id, level)
    if noted then
        windower.add_to_chat(207, ('SortieLog: %s checks as level %d'):format(noted.name, level))
    else
        windower.add_to_chat(207, ("SortieLog: couldn't read a level from that /check (message %d, %s, params %s / %s)"):format(
            packet.Message, mob and mob.name or 'no monster', tostring(packet['Param 1']), tostring(packet['Param 2'])))
    end
end

function levels.check(mob)
    if not settings.autocheck or not levels.zone() or state.level_checked[mob.id] then return end
    local current = windower.ffxi.get_mob_by_target('t')
    if not current or current.id ~= mob.id then return end
    state.level_checked[mob.id] = true
    levels.ask()
    windower.send_command('input /check <t>')
end

-- Points you earn from a kill (experience, limit, capacity, exemplar), by message id. The ruleset
-- ('map points') says which ids are which, so a missing or wrong id needs no new addon. They
-- come in their own packet (0x02D, read where incoming packets are handled), not as action
-- messages. One 'points' row per gain, with the amount in 'damage' and the kind in 'detail';
-- the site works out the rates.
-- (Kept on the rules table: this file is at Lua's limit of 200 top-level locals.)
rules.points = bind_rule('maps:points', { [8] = 'xp', [105] = 'xp', [253] = 'xp', [371] = 'lp', [372] = 'lp',
                                          [718] = 'cp', [735] = 'cp', [809] = 'ep', [810] = 'ep' })

-- 0x02D: who (bytes 5-8), the other party (9-12), the amount (Param 1, 17-20), the message (25-26).
rules.points_packet = function(data)
    if #data < 26 then return end
    local function u32(at) return data:byte(at) + data:byte(at + 1) * 0x100 + data:byte(at + 2) * 0x10000 + data:byte(at + 3) * 0x1000000 end
    local message_id = (data:byte(25) + data:byte(26) * 0x100) % 1024
    local points = rules.points[message_id]
    if not points then return end
    local player = windower.ffxi.get_player()
    local amount = u32(17)
    if not player or (u32(5) ~= player.id and u32(9) ~= player.id) or amount <= 0 then return end   -- only your own
    state.me_id = player.id
    local row = base_row('points', player.id, player.name, nil)
    row.damage, row.msg, row.detail = amount, message_id, points
    emit(row)
end

local function handle_action_message(actor_id, target_id, message_id, param_1)
    message_id = message_id % 0x8000   -- the top bit is a flag, not part of the number
    if MSG_DEFEAT[message_id] then
        state.mob_tags[target_id] = nil
        state.ws_history[target_id] = nil
        state.mob_level[target_id], state.level_checked[target_id] = nil, nil   -- its id comes back on a new monster
        for caster, geo in pairs(state.geo) do
            if geo.mob_id == target_id then state.geo[caster] = nil end
        end
        return
    end
    if not state.mob_tags[target_id] then return end
    local status, applied = status_change(message_id, param_1)
    if not status then return end
    local mob = windower.ffxi.get_mob_by_id(target_id)
    if mob then apply_status(mob, status, applied, actor_id, '', nil) end
end

-------------------------------------------------------------------------------
-- Stats: Attack (0x061), weapon type, Accuracy (/checkparam)
-------------------------------------------------------------------------------

local function equipped(equipment, slot)
    local index = equipment and equipment[slot]
    if not index or index == 0 then return nil end
    local item = windower.ffxi.get_items(equipment[slot .. '_bag'], index)
    return item and item.id and res.items[item.id]
end

local function refresh_weapon()
    local equipment = windower.ffxi.get_items('equipment')
    local main, sub = equipped(equipment, 'main'), equipped(equipment, 'sub')
    if not main then
        state.weapon, state.main_weapon, state.main_dmg = 'Hand-to-Hand', nil, nil
    else
        local skill = main.skill and res.skills[main.skill]
        state.weapon = skill and skill.en or nil
        state.main_weapon, state.main_dmg = main.en, main.damage
    end
    -- Only a weapon in the sub slot counts (not a shield or grip).
    if sub and sub.damage and sub.damage > 0 then
        state.sub_weapon, state.sub_dmg = sub.en, sub.damage
    else
        state.sub_weapon, state.sub_dmg = nil, nil
    end
end

local function handle_char_stats(data)
    local packet = packets.parse('incoming', data)
    if packet and packet.Attack then
        state.attack = packet.Attack
    end
    refresh_weapon()
end

-------------------------------------------------------------------------------
-- Accuracy: /checkparam results remembered per buff + gear state
--
-- Accuracy isn't in any status packet, and it changes with every song, bubble, food or gear
-- piece. So each /checkparam result is stored under a signature of your current buffs and
-- equipped items. When you return to a known state it's reused; in an unknown state rows get
-- no Accuracy (never a stale one), and with autocheck on, /checkparam is run once the state
-- has settled, with its output hidden.
-------------------------------------------------------------------------------

local ACC_TTL = 600            -- remembered Accuracy expires after 10 minutes (potencies drift)
local AUTOCHECK_SETTLE = 3     -- seconds the state must be unchanged before an automatic check
local AUTOCHECK_GAP = 20       -- minimum seconds between automatic checks
local CHECK_WINDOW = 4         -- seconds after /checkparam during which results are captured

-- /checkparam result messages, found from Windower's message templates: anything that reports
-- a number next to Accuracy, Attack, Evasion or Defense.
local CHECK_MSG = {}
for id, message in pairs(res.action_messages or {}) do
    local text = message.en and message.en:lower()
    if text and text:find('${number}', 1, true) then
        local acc = text:find('accuracy', 1, true)
        if acc or text:find('attack', 1, true) or text:find('evasion', 1, true) or text:find('defense', 1, true) then
            local before = acc and text:sub(math.max(1, acc - 8), acc - 1) or ''
            local melee_acc = acc and not before:find('ranged', 1, true) and not before:find('magic', 1, true)
            local att = text:find('attack', 1, true)
            CHECK_MSG[id] = { melee_acc = melee_acc and true or false, acc_first = melee_acc and (not att or acc < att) }
        end
    end
end

-- Buffs that come and go constantly but can't change Accuracy. Leaving them out keeps the
-- state stable (a DNC gains and spends Finishing Moves every few seconds).
local VOLATILE_BUFFS = { '^Finishing Move', '^Copy Image', 'Samba', 'Saber Dance', 'Fan Dance',
    '^Haste', '^Flurry', '^Refresh', '^Regen', '^Protect', '^Shell', '^Phalanx', '^Stoneskin', '^Blink',
    '^Aquaveil', '^Reraise', '^Sneak', '^Invisible', '^Deodorize', 'Spikes$', '^Third Eye', '^Seigan',
    '^Sublimation', '^Presto', '^Contradance', '^Grand Pas', '^Climactic', '^Striking', '^Ternary',
    '^Building', '^Wild Flourish', '^Healing', '^Dedication', '^Commitment', '^Weakness' }
local volatile_cache = {}

local function volatile(id)
    if volatile_cache[id] == nil then
        local buff = res.buffs[id]
        local name = buff and buff.en or ''
        local hit = false
        for _, pattern in ipairs(VOLATILE_BUFFS) do
            if name:find(pattern) then hit = true break end
        end
        volatile_cache[id] = hit
    end
    return volatile_cache[id]
end

local function signature()
    local player = windower.ffxi.get_player()
    if not player then return nil end
    local buffs = {}
    for _, id in ipairs(player.buffs or {}) do
        if not volatile(id) then buffs[#buffs + 1] = id end
    end
    table.sort(buffs)
    local gear = {}
    local equipment = windower.ffxi.get_items('equipment') or {}
    for i, slot in ipairs(EQUIP_SLOTS) do
        local index = equipment[slot]
        local item = index and index ~= 0 and windower.ffxi.get_items(equipment[slot .. '_bag'], index)
        gear[i] = item and item.id or 0
    end
    return table.concat(buffs, '.') .. '|' .. table.concat(gear, '.')
end

local function use_cached_accuracy()
    local known = state.sig and state.acc_cache[state.sig]
    if known and socket.gettime() - known.t <= ACC_TTL then
        state.accuracy, state.acc_sub = known.main, known.sub
    else
        state.accuracy, state.acc_sub = nil, nil
    end
end

local function open_check(hide)
    state.check = { sig = state.sig, t = socket.gettime(), hide = hide, parts = {} }
end

local function check_open()
    return state.check and socket.gettime() - state.check.t <= CHECK_WINDOW
end

local function record_accuracy(value, source)
    local check = state.check
    if not check or check.sig ~= state.sig then return end   -- state changed mid-check: discard
    check.parts[#check.parts + 1] = value
    local main, sub = check.parts[1], check.parts[2]
    state.acc_cache[check.sig] = { main = main, sub = sub, t = socket.gettime() }
    use_cached_accuracy()
    if not check.hide and #check.parts == 1 then
        windower.add_to_chat(207, ('SortieLog: accuracy %d recorded for this buff/gear state (%s)'):format(main, source))
    end
end

-- Pulls melee Accuracy numbers out of /checkparam chat text, skipping ranged and magic accuracy.
local function parse_accuracy(text)
    local lower = text:lower():gsub(',', '')
    local found = {}
    local start = 1
    while true do
        local s, e = lower:find('accuracy', start, true)
        if not s then break end
        local before = lower:sub(math.max(1, s - 8), s - 1)
        if not before:find('ranged', 1, true) and not before:find('magic', 1, true) then
            local number = lower:match('^%D-(%d+)', e + 1)
            if number then found[#found + 1] = tonumber(number) end
        end
        start = e + 1
    end
    return found
end

-- 0x029 message packets: capture (and, for automatic checks, hide) /checkparam results.
local function handle_check_packet(data)
    if not check_open() then return false end
    local packet = packets.parse('incoming', data)
    local info = packet and CHECK_MSG[packet.Message]
    if not info or packet.Actor ~= state.me_id then return false end
    state.check.via_packet = true
    if info.melee_acc then
        record_accuracy(info.acc_first and packet['Param 1'] or packet['Param 2'], 'checkparam')
    end
    return state.check.hide
end

-- Chat text fallback, and hiding of text lines from automatic checks.
local function handle_incoming_text(text)
    if not text or not check_open() then return false end
    local lower = text:lower()
    local is_check = lower:find('accuracy', 1, true) or lower:find('evasion', 1, true)
        or lower:find('defense', 1, true) or (lower:find('attack', 1, true) and lower:find('%d'))
    if not is_check then return false end
    local player = windower.ffxi.get_player()
    if not player or not text:find(player.name, 1, true) then return false end
    if not state.check.via_packet then
        for _, value in ipairs(parse_accuracy(text)) do record_accuracy(value, 'checkparam text') end
    end
    return state.check.hide
end

local function run_checkparam(hide)
    open_check(hide)
    state.last_autocheck = socket.gettime()
    windower.chat.input('/checkparam <me>')
end

-- Called a few times a second: signature changes, automatic checks, luopan lifetimes.
local function tick()
    local now = socket.gettime()
    if now - state.tick < 0.5 then return end
    state.tick = now
    local sig = signature()
    if sig and sig ~= state.sig then
        state.sig, state.sig_since = sig, now
        use_cached_accuracy()
    elseif state.accuracy and state.sig and state.acc_cache[state.sig]
        and now - state.acc_cache[state.sig].t > ACC_TTL then
        use_cached_accuracy()
    end
    local player = windower.ffxi.get_player()
    if settings.autocheck and player and player.status == 1 and sig and not state.accuracy
        and now - state.sig_since >= AUTOCHECK_SETTLE and now - state.last_autocheck >= AUTOCHECK_GAP
        and not check_open() then
        run_checkparam(true)
    end

    -- Geo bubbles last while the caster's luopan is alive.
    local party = windower.ffxi.get_party() or {}
    local pets = {}
    for key, member in pairs(party) do
        if type(member) == 'table' and type(key) == 'string' and key:match('^[pa]%d+$') and member.mob then
            pets[member.mob.id] = member.mob.pet_index
        end
    end
    for caster, geo in pairs(state.geo) do
        local index = pets[caster]
        local luopan = index and windower.ffxi.get_mob_by_index(index)
        local alive = luopan and luopan.name == 'Luopan' and (luopan.hpp or 0) > 0
        if alive then
            geo.seen = true
        elseif geo.seen or now - geo.t > 10 then
            state.geo[caster] = nil
            if geo.mob_id then clear_tag(geo.mob_id, 'geo:' .. caster, caster) end
        end
    end
end

-------------------------------------------------------------------------------
-- In-game advice (same arithmetic as the server's advice.py)
-------------------------------------------------------------------------------

local PDIF_CAP = { ['1h'] = 3.25, h2h = 3.5, gkt = 3.5, ['2h'] = 3.75, scythe = 4.0 }
local CLASS = { Dagger = '1h', Sword = '1h', Axe = '1h', Katana = '1h', Club = '1h', ['Hand-to-Hand'] = 'h2h',
                ['Great Katana'] = 'gkt', ['Great Sword'] = '2h', ['Great Axe'] = '2h', Polearm = '2h',
                Staff = '2h', Scythe = 'scythe' }
local MAIN_HIT_CAP = { ['1h'] = 99, h2h = 99, gkt = 95, ['2h'] = 95, scythe = 95 }
local CAP_MARGIN = 0.03
local hud = texts.new('', settings.hud)

local function effect_of(tag, effects)
    if effects[tag] then return effects[tag] end
    return effects[tag:match('^([^+]*)')]
end

-- Debuffs with a fixed DEF Down (Dia's tiers; Light Shot adds to a Dia that's up), in percent,
-- from the ruleset. Used until the server has measured one on this monster.
local DEF_DOWN = bind_rule('maps:def_down', {})
local DIA_TIERS = { ['Dia'] = true, ['Dia II'] = true, ['Dia III'] = true, ['Diaga'] = true }

-- DEF with the debuffs in tags up.
local function defense_now(profile, tags)
    local defense, dia = profile.def, nil
    local ordered = {}
    for _, tag in ipairs(tags) do
        if tag:sub(1, 10) == 'Light Shot' then ordered[#ordered + 1] = tag else table.insert(ordered, 1, tag) end
    end
    for _, tag in ipairs(ordered) do
        if not profile.base_includes[tag] then
            local effect = effect_of(tag, profile.def_effects)
            if not effect then
                effect = effect_of(tag, DEF_DOWN)
                if effect and tag:sub(1, 10) == 'Light Shot' then
                    effect = dia and effect * 100 / (100 + dia) or nil   -- adds to Dia's reduction; nothing without it
                end
            end
            if effect then
                defense = defense * (1 + effect / 100)
                if DIA_TIERS[tag:match('^([^+]*)')] then dia = effect end
            end
        end
    end
    return defense
end

local function fmt(n)
    local s = tostring(math.floor(n + 0.5))
    return (s:reverse():gsub('(%d%d%d)', '%1,'):reverse():gsub('^,', ''))
end

-- What to change against this monster, worked out from its profile and your live Attack and
-- Accuracy. The debuffs on it still count in the arithmetic; they just aren't printed.
--   acc_short   main-hand Accuracy needed to reach the hit cap (nil when capped or unknown)
--   acc_bound   true when the Evasion is only an upper limit, so acc_short is "at most"
--   ws_capped   true / false from your last weapon skill's Attack, nil when unknown or at the edge
--   atk_short   Attack your weapon skill is under the pDIF cap
--   pdl         how much damage limit still pays off once capped (percent)
--   mode        the WeaponskillMode that fits (settings.modes)
local function advise(profile, mob)
    local a = {}
    local tags = {}
    for tag in tag_labels(mob.id):gmatch('[^;]+') do tags[#tags + 1] = tag end
    local class = CLASS[state.weapon or ''] or '1h'
    local cap = PDIF_CAP[class]
    local cap_ratio = cap + 0.375
    local correction = 0.05 * (profile.level or 0)

    if profile.def and state.attack then
        local defense = defense_now(profile, tags)
        a.def_now = defense
        local ws = state.last_ws
        if ws then
            a.set_pdl = ws.pdl
            local ws_ratio = ws.attack / defense - correction
            if ws_ratio >= cap_ratio * (1 + CAP_MARGIN) then
                a.ws_capped = true
                a.pdl = math.floor(math.max((ws_ratio - 0.375) / cap - 1, 0) * 100 + 0.5)
            elseif ws_ratio <= cap_ratio * (1 - CAP_MARGIN) then
                a.ws_capped = false
                a.atk_short = (cap_ratio + correction) * defense - ws.attack
            else
                a.ws_edge = true
            end
        else
            a.no_ws = true
        end
    end

    local evasion, bound = profile.eva, false
    if not evasion and profile.eva_max then evasion, bound = profile.eva_max, true end
    if evasion and state.accuracy then
        -- Distract and Quick Step add up; Torpor, Feint and Evasion Down don't stack, so only the
        -- strongest of those counts.
        local strongest
        for _, tag in ipairs(tags) do
            local effect = effect_of(tag, profile.eva_effects)
            if effect then
                local lower = tag:lower()
                if lower:find('torpor', 1, true) or lower:find('feint', 1, true) or lower:find('evasion down', 1, true) then
                    strongest = strongest and math.min(strongest, effect) or effect
                else
                    evasion = evasion + effect
                end
            end
        end
        evasion = evasion + (strongest or 0)
        local short = evasion + 2 * (MAIN_HIT_CAP[class] - 75 + 2 * (profile.level or 0)) - state.accuracy
        a.acc_known = true
        if short > 0 then a.acc_short, a.acc_bound = short, bound end
    end

    if a.ws_capped ~= nil then
        a.mode = settings.modes[(a.ws_capped and 'capped' or 'below') .. (a.acc_short and '_acc' or '')]
    end
    return a
end

-- The one thing to do, in the words the sets are known by, and why.
local function verdict(a)
    local mode = a.mode and a.mode ~= 'HighBuff' and (' (%s)'):format(a.mode) or ''
    if a.acc_short then
        local why = ('%s%s Accuracy Short'):format(a.acc_bound and 'Up to ' or '', fmt(a.acc_short))
        if a.ws_capped == false then why = why .. (', %s Attack Under Cap'):format(fmt(a.atk_short)) end
        return 'More Accuracy' .. mode, why
    elseif a.ws_capped == false then
        return 'More Attack' .. mode, ('%s Attack Under the Cap'):format(fmt(a.atk_short))
            .. (a.set_pdl and a.set_pdl > 0 and (", Gear's %d%% PDL Idle"):format(a.set_pdl) or '')
    elseif a.ws_capped then
        if a.set_pdl and a.set_pdl > a.pdl then   -- more damage limit worn than this much Attack can use
            return 'HighBuff', ("Only %d%% of Gear's %d%% PDL Counts"):format(a.pdl, a.set_pdl)
        elseif a.set_pdl and a.set_pdl > 0 then
            return 'HighBuff', ("Gear's %d%% PDL All Counts, Room for %d%%"):format(a.set_pdl, a.pdl)
        end
        return 'HighBuff', a.pdl > 0 and ('Attack Capped, PDL Helps up to %d%%'):format(a.pdl) or 'Attack Capped'
    elseif a.ws_edge then
        return 'No Change', 'Attack Is Right at the Cap'
    elseif a.no_ws then
        return a.acc_known and 'Accuracy Capped' or 'Checking', 'Weapon Skill Once to Check Attack'
    elseif a.acc_known then
        return 'Accuracy Capped', 'Attack: Still Learning Its DEF'
    end
    return 'Still Learning', 'Not Enough Hits Logged Yet'
end

-- Same label as the server's variants.py: a variant flag (hard, normal, v<n>), or the level /check
-- gave for this monster where the run sets it (lv<n>), picks that variant's profile only (hard
-- mode never falls back to normal numbers); otherwise zone-qualified, then plain.
profile_for = function(name, mob_id)
    local variant
    for flag in pairs(state.flags) do
        local f = flag:lower()
        if (f == 'hard' or f == 'normal' or f:match('^v%d%d?$')) and (not variant or f < variant) then variant = f end
    end
    local level = mob_id and state.mob_level[mob_id]
    if level then
        local f = 'lv' .. level
        if not variant or f < variant then variant = f end
    end
    local zone = zone_name()
    local candidates
    if variant then
        candidates = { ('%s [%s] @ %s'):format(name, variant, zone), ('%s [%s]'):format(name, variant) }
    else
        candidates = { ('%s @ %s'):format(name, zone), name }
    end
    for _, label in ipairs(candidates) do
        if profiles[label] then return profiles[label], label end
    end
    return nil, candidates[#candidates]
end

-- The box: the monster, what it's weak and strong against (from the bestiary), and which set to use.
local HUD_COLOR = { label = { 150, 155, 175 }, weak = { 140, 225, 150 }, strong = { 245, 150, 150 },
                    go = { 255, 215, 110 }, why = { 205, 208, 220 } }
local function tint(color, text)
    return ('\\cs(%d,%d,%d)%s\\cr'):format(color[1], color[2], color[3], text)
end
-- Nothing here is lined up with spaces: where the font isn't installed (Consolas on a Steam
-- Deck) the game draws a proportional one, and padded columns come out ragged. A label is
-- followed by its value, and the answer stands on a line of its own.
local function hud_line(label, color, text)
    return tint(HUD_COLOR.label, label .. ': ') .. tint(color, text)
end

local function hud_update()
    local player = windower.ffxi.get_player()
    local mob = windower.ffxi.get_mob_by_target and windower.ffxi.get_mob_by_target('t')
    if not settings.hud.enabled or not player or not mob or not mob.is_npc or mob.spawn_type ~= 16 then
        hud:hide()
        state.advice = nil
        return
    end
    local profile, label = profile_for(mob.name, mob.id)
    if not profile then
        hud:text(label .. '\n' .. tint(HUD_COLOR.why, 'Still Learning This One'))
        hud:show()
        state.advice = nil
        return
    end
    local a = advise(profile, mob)
    state.advice = a
    local lines = { label }
    local none = 'None Listed'
    if (profile.weak or none) == none and (profile.strong or none) == none then
        if profile.weak or profile.strong then   -- listed, and it takes normal damage from everything
            lines[#lines + 1] = tint(HUD_COLOR.label, 'No Weaknesses or Strengths Listed')
        end
    else
        lines[#lines + 1] = hud_line('Weak', HUD_COLOR.weak, profile.weak or none)
        lines[#lines + 1] = hud_line('Strong', HUD_COLOR.strong, profile.strong or none)
    end
    local what, why = verdict(a)
    lines[#lines + 1] = tint(HUD_COLOR.go, what .. (settings.automode and a.mode and ' (Auto)' or ''))
    lines[#lines + 1] = tint(HUD_COLOR.why, why .. (profile.confident and '' or ' (Rough)'))
    hud:text(table.concat(lines, '\n'))
    hud:show()
end

local function automode_step(now)
    local mode = state.advice and state.advice.mode
    if mode ~= state.suggested then
        state.suggested, state.suggested_since = mode, now
        return
    end
    if not settings.automode or not mode or mode == state.applied_mode then return end
    if now - state.suggested_since < 8 then return end
    if state.pending_ws and now - state.pending_ws.t < 3 then return end   -- not mid weapon skill
    windower.send_command('gs c set WeaponskillMode ' .. mode)
    state.applied_mode = mode
    windower.add_to_chat(207, 'SortieLog: WeaponskillMode -> ' .. mode)
end

local function heartbeat(now)
    -- In lean mode, per-hit rows aren't uploaded for known targets; a status row every 10 s keeps
    -- the dashboard's live panel current.
    if not settings.lean or now - state.last_heartbeat < 10 then return end
    local player = windower.ffxi.get_player()
    local mob = windower.ffxi.get_mob_by_target and windower.ffxi.get_mob_by_target('t')
    if not player or player.status ~= 1 or not mob or not mob.is_npc or mob.spawn_type ~= 16 then return end
    state.last_heartbeat = now
    local row = base_row('state', state.me_id, player.name, mob)
    emit(row)
end

-- Food. The game only shows a "Food" status, not which food. So the item you use is noted, and
-- if the Food status follows it within a few seconds that item was the food. One 'food' row is
-- logged with its name and the game's own description of it (which lists what it gives), and
-- again in each new zone so every run knows what you'd eaten. The server keeps the stats per
-- food, so the description is only read there once.
local function has_food()
    local player = windower.ffxi.get_player()
    for _, id in ipairs(player and player.buffs or {}) do
        if id == BUFF_FOOD then return true end
    end
    return false
end

local function food_row()
    local player = windower.ffxi.get_player()
    if not player or not state.food then return end
    local row = base_row('food', state.me_id, player.name, nil)
    local text = state.food.text and state.food.text:gsub('[\r\n]+', ' / '):gsub('|', ' ') or ''
    row.detail = state.food.name .. '|' .. text
    emit(row)
    state.food_zone = row.zone
end

local function food_tick(now)
    local eaten = has_food()
    if not eaten then
        if state.food then state.food, state.food_zone = nil, nil end
        if state.item_used and now - state.item_used.t > 10 then state.item_used = nil end
        return
    end
    if not state.food and state.item_used and now - state.item_used.t <= 10 then
        local item = res.items[state.item_used.id]
        local ok, text = pcall(function() return res.item_descriptions[state.item_used.id].en end)
        state.food = { name = item and item.en or tostring(state.item_used.id), text = ok and text or nil }
        state.item_used = nil
        food_row()
    elseif state.food and state.food_zone ~= zone_name() then
        food_row()
    end
end

local hud_tick = 0
local function advice_tick()
    local now = socket.gettime()
    if now - hud_tick < 0.5 then return end
    hud_tick = now
    hud_update()
    automode_step(now)
    heartbeat(now)
    food_tick(now)
    party_tp_tick(now)
end

-------------------------------------------------------------------------------
-- Events
-------------------------------------------------------------------------------

local function report_error(err)
    windower.add_to_chat(167, 'SortieLog error: ' .. tostring(err))
end

windower.register_event('action', function(act)
    local ok, err = pcall(handle_action, act)
    if not ok then report_error(err) end
end)

windower.register_event('action message', function(actor_id, target_id, actor_index, target_index, message_id, param_1)
    local ok, err = pcall(handle_action_message, actor_id, target_id, message_id, param_1)
    if not ok then report_error(err) end
end)

windower.register_event('outgoing chunk', function(id, data, modified, injected, blocked)
    if blocked or type(data) ~= 'string' then return end
    if id == 0x050 then          -- one piece: item index, slot, bag
        worn_set(data:byte(6), data:byte(7), data:byte(5))
        return
    elseif id == 0x051 then      -- a whole set: a count, then four bytes per piece
        for i = 0, math.min(data:byte(5) or 0, 16) - 1 do
            local at = 9 + i * 4
            worn_set(data:byte(at + 1), data:byte(at + 2), data:byte(at))
        end
        return
    end
    if id == 0x0DD then          -- a /check
        local ok, err = pcall(levels.sent, data)
        if not ok then report_error(err) end
        return
    end
    if id ~= 0x01A then return end
    local ok, packet = pcall(packets.parse, 'outgoing', data)
    if not ok or not packet or packet.Category ~= 7 then return end
    local player = windower.ffxi.get_player()
    if player then
        -- Seen twice when another addon re-sends it: the later one is in its true place among the swaps.
        state.pending_ws = { tp = player.vitals.tp, t = socket.gettime(), ws_id = packet.Param, gear = gear_now() }
    end
end)

windower.register_event('incoming chunk', function(id, data)
    if id == 0x061 then
        local ok, err = pcall(handle_char_stats, data)
        if not ok then report_error(err) end
    elseif id == 0x02D then      -- experience, capacity, exemplar or limit points
        local ok, err = pcall(rules.points_packet, data)
        if not ok then report_error(err) end
    elseif id == 0x0DD or id == 0x0DF then      -- a party member's name, job, HP and so on
        local ok, err = pcall(named.party_packet, data)
        if not ok then report_error(err) end
    elseif id == 0x029 then
        local read, err = pcall(levels.packet, data)
        if not read then report_error(err) end
        local ok, block = pcall(handle_check_packet, data)
        if not ok then report_error(block) elseif block then return true end
    end
end)

windower.register_event('incoming text', function(original)
    local ok, block = pcall(handle_incoming_text, original)
    if not ok then report_error(block) elseif block then return true end
end)

windower.register_event('outgoing text', function(original)
    if original and original:lower():find('^%s*/checkparam') and not check_open() then
        open_check(false)   -- a /checkparam you typed: capture it too, and show it
    end
end)

windower.register_event('zone change', function(new_id)
    pcall(tally_flush, true)
    -- A 'zone' row marks where one run ends and the next begins. Without it, Temenos, a minute in
    -- Mhaura with nothing logged, and Temenos again would look like one long run.
    pcall(function()
        local player = windower.ffxi.get_player()
        local row = base_row('zone', state.me_id, player and player.name or '', nil)
        if new_id and res.zones[new_id] then row.zone = zone_name(new_id) end
        emit(row)
    end)
    state.mob_tags, state.auras, state.geo, state.recent_ja = {}, {}, {}, {}
    for id in pairs(named.jobs) do named.unsent[id] = true end   -- each run says who was in it
    state.acc_cache, state.sig = {}, nil   -- new run: buff potencies may differ
    state.accuracy, state.acc_sub = nil, nil
    state.ws_history = {}
    state.mob_level, state.level_checked = {}, {}   -- monster ids are reused in the next run
    profiles_meta.next = socket.gettime() + 5
    refresh_party(true)
end)

local http_error_reported = false
local tick_error_reported = false
windower.register_event('prerender', function()
    local ok, err = pcall(http_poll)
    if not ok and not http_error_reported then
        http_error_reported = true
        report_error(err)
    end
    ok, err = pcall(tick)
    if not ok and not tick_error_reported then
        tick_error_reported = true
        report_error(err)
    end
    pcall(tally_flush)
    pcall(levels.tick)
    ok, err = pcall(advice_tick)
    if not ok and not tick_error_reported then
        tick_error_reported = true
        report_error(err)
    end
end)

windower.register_event('load', 'login', function()
    resolve_host()
    if settings.http.enabled then http_resolve() end
    refresh_party(true)
    pcall(refresh_weapon)
    if not state.session then open_session() end
end)

windower.register_event('unload', 'logout', function()
    pcall(tally_flush, true)
    close_file()
    config.save(settings)   -- keeps the HUD where you dragged it
end)

-------------------------------------------------------------------------------
-- Commands
-------------------------------------------------------------------------------

local function say(text)
    windower.add_to_chat(207, 'SortieLog: ' .. text)
end

local function show_status()
    say(('session %s | csv %s | udp %s -> %s:%d | party %s | targets %s'):format(
        tostring(state.session), settings.csv and 'on' or 'off', settings.udp.enabled and 'on' or 'off',
        tostring(settings.udp.host), settings.udp.port, settings.log_party and 'on' or 'off',
        settings.only_targets == '' and 'all' or settings.only_targets))
    say(('http %s -> %s (%s) | key %s | queued %d | sent %d | %s'):format(
        settings.http.enabled and 'on' or 'off', tostring(settings.http.url),
        http.target and http.target.ip or 'unresolved', settings.token == '' and 'missing' or 'set',
        #http.queue, http.sent, tostring(http.status)))
    say('flags: ' .. (names_from_set(state.flags) ~= '' and names_from_set(state.flags) or 'none'))
    local cached = 0
    for _ in pairs(state.acc_cache) do cached = cached + 1 end
    say(('attack %s | accuracy %s / %s | weapon %s | autocheck %s | %d states measured'):format(
        tostring(state.attack), tostring(state.accuracy or 'unknown for this state'), tostring(state.acc_sub),
        tostring(state.weapon), settings.autocheck and 'on' or 'off', cached))
    say(('rules version %d (%s, %s)'):format(rules.version, rules.source, rules_meta.status))
    local notice = upgrade_notice()
    if notice then say(notice) end
    say(('profiles %s | hud %s | lean %s | automode %s'):format(profiles_meta.status,
        settings.hud.enabled and 'on' or 'off', settings.lean and 'on' or 'off', settings.automode and 'on' or 'off'))
    say(('main %s (DMG %s) | sub %s (DMG %s)'):format(tostring(state.main_weapon), tostring(state.main_dmg),
        tostring(state.sub_weapon), tostring(state.sub_dmg)))
    say('debuffs on target: ' .. (function()
        local target = windower.ffxi.get_mob_by_target and windower.ffxi.get_mob_by_target('t')
        local labels = target and tag_labels(target.id) or ''
        return labels ~= '' and labels or 'none'
    end)())
end

windower.register_event('addon command', function(command, ...)
    local args = { ... }
    command = (command or 'status'):lower()
    if command == 'status' then
        show_status()
    elseif command == 'udp' then
        settings.udp.enabled = (args[1] or ''):lower() == 'on'
        config.save(settings)
        resolve_host()
        show_status()
    elseif command == 'host' and args[1] then
        settings.udp.host = args[1]
        if tonumber(args[2]) then settings.udp.port = tonumber(args[2]) end
        config.save(settings)
        resolve_host()
        show_status()
    elseif command == 'update' then
        if http.request and http.request.kind == 'addon' then
            say('already downloading the newest addon')
        else
            http.update_wanted, http.update_force = true, (args[1] or ''):lower() == 'force'
            if not http.target then http_resolve() end
            say(('asking %s for the newest addon (this is %s)'):format(settings.http.url, _addon.version))
        end
    elseif command == 'http' then
        settings.http.enabled = (args[1] or ''):lower() == 'on'
        config.save(settings)
        if settings.http.enabled then http_resolve() end
        show_status()
    elseif command == 'url' and args[1] then
        local target, err = parse_http_url(args[1])
        if not target then
            say(err)
        else
            settings.http.url = args[1]
            config.save(settings)
            http_resolve()
            show_status()
        end
    elseif command == 'flush' then
        http.next_attempt, http.last_send, http.backoff = 0, 0, HTTP_FLUSH_SECONDS
        say(('sending %d queued rows'):format(#http.queue))
    elseif command == 'token' and args[1] then
        settings.token = args[1]:lower() == 'clear' and '' or args[1]
        config.save(settings)
        say(settings.token == '' and 'token cleared' or 'token set')
    elseif command == 'targets' then
        settings.only_targets = table.concat(args, ' ')
        config.save(settings)
        show_status()
    elseif command == 'flag' and args[1] then
        local name = args[1]:lower()
        if name == 'clear' then
            state.flags = {}
        else
            local mode = (args[2] or 'on'):lower()
            state.flags[name] = (mode ~= 'off') or nil
        end
        local row = base_row('flag', state.me_id, '', nil)
        row.detail = names_from_set(state.flags)
        emit(row)
        say('flags: ' .. (row.detail ~= '' and row.detail or 'none'))
    elseif command == 'acc' and tonumber(args[1]) then
        if state.sig then
            state.acc_cache[state.sig] = { main = tonumber(args[1]), sub = tonumber(args[2]), t = socket.gettime() }
        end
        state.accuracy, state.acc_sub = tonumber(args[1]), tonumber(args[2])
        say(('accuracy main %d%s for this buff/gear state'):format(state.accuracy,
            state.acc_sub and (' sub ' .. state.acc_sub) or ''))
    elseif command == 'hud' then
        settings.hud.enabled = (args[1] or ''):lower() ~= 'off'
        config.save(settings)
        if not settings.hud.enabled then hud:hide() end
        say('HUD ' .. (settings.hud.enabled and 'on' or 'off'))
    elseif command == 'lean' then
        settings.lean = (args[1] or ''):lower() == 'on'
        config.save(settings)
        say('lean ' .. (settings.lean and 'on: per-hit rows for well-known targets stay in the CSV' or 'off'))
    elseif command == 'automode' then
        settings.automode = (args[1] or ''):lower() == 'on'
        config.save(settings)
        state.applied_mode = nil
        say('automode ' .. (settings.automode and 'on: WeaponskillMode follows the suggestion' or 'off'))
    elseif command == 'profiles' then
        profiles_meta.next = 0
        say(('profiles: %s, refreshing'):format(profiles_meta.status))
    elseif command == 'checkparam' then
        run_checkparam(false)
    elseif command == 'autocheck' then
        settings.autocheck = (args[1] or ''):lower() ~= 'off'
        config.save(settings)
        say('autocheck ' .. (settings.autocheck and 'on' or 'off'))
    elseif command == 'flags' then
        say('flags: ' .. (names_from_set(state.flags) ~= '' and names_from_set(state.flags) or 'none'))
    elseif command == 'note' then
        local row = base_row('note', state.me_id, '', nil)
        row.detail = table.concat(args, ' ')
        emit(row)
        say('note logged')
    elseif command == 'new' then
        open_session()
        say('new session ' .. state.session)
    elseif command == 'test' then
        local row = base_row('test', state.me_id, '', nil)
        row.detail = 'test row'
        emit(row)
        say('test row written' .. (settings.udp.enabled and (' and sent to ' .. tostring(state.ip)) or ''))
    else
        say('commands: status, hud on|off, lean on|off, automode on|off, profiles, http on|off, url <http://host>, token <key>|clear, flush, checkparam, autocheck on|off, acc <main> [sub], udp on|off, host <ip> [port], token <t>|clear, targets <names>, flag <name> [on|off], flags, note <text>, new, test')
    end
end)
