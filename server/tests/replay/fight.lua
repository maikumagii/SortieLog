-- Simulated fight timeline for SortieLog: auto-checkparam memory and debuff tags.
local addon_file, out_dir = arg[1], arg[2]
local handlers, chat, inputs = {}, {}, {}
requests = {}
rules_reply = io.open(arg[3]):read('*a'):gsub('^rules\t%d+', 'rules\t99'):gsub('addon\t[%d%.]+\t[%d%.]+', 'addon\t9.0.0\t0.7.0')
local now = 1800000000.0
local buffs = { 33 }                  -- Haste
local luopan = nil                    -- mob table for the GEO's luopan
local function check(cond, msg) if not cond then error('FAILED: ' .. msg, 2) end print('ok  ' .. msg) end

hud_text, profiles_reply, addon_reply, commands = '', '', '', {}
package.preload['texts'] = function() return { new = function() return { text = function(_, t) hud_text = t end, show = function() end, hide = function() end } end } end
package.preload['config'] = function()
    return { load = function(d) d.http.enabled = true; d.http.url = 'http://sortie.example.test:18085'; d.token = 'goodkey'; return d end, save = function() end }
end
package.preload['resources'] = function()
    return {
        buffs = { [96] = { en = 'Enthunder' }, [251] = { en = 'Food' }, [33] = { en = 'Haste' }, [214] = { en = 'March' }, [134] = { en = 'Dia' },
                  [148] = { en = 'Evasion Down' }, [386] = { en = 'Sluggish Daze 3' },
                  [91] = { en = 'Attack Boost' }, [549] = { en = 'Attack Boost' }, [198] = { en = 'Minuet' }, [317] = { en = 'Chaos Roll' } },
        jobs = { [17] = { ens = 'COR' }, [21] = { ens = 'GEO' }, [10] = { ens = 'BRD' } },
        weapon_skills = { [36] = { en = 'Black Halo' } },
        spells = { [164] = { en = 'Thunder VI' }, [25] = { en = 'Dia III' }, [24] = { en = 'Dia II' }, [843] = { en = 'Distract III' }, [799] = { en = 'Geo-Frailty' },
                   [770] = { en = 'Indi-Fury' }, [398] = { en = 'Valor Minuet V', type = 'BardSong' } },
        job_abilities = { [36] = { en = 'Saboteur' }, [202] = { en = 'Box Step' }, [244] = { en = 'Bolster' }, [386] = { en = 'Entrust' }, [105] = { en = 'Chaos Roll' },
                          [132] = { en = 'Light Shot' } },
        zones = { [133] = { en = 'Outer Ra\'Kaznar [U2]' } },
        item_descriptions = { [21000] = { en = 'DMG:130 Delay:176\nPhysical damage limit +10%' },
                              [25000] = { en = 'DMG:38 Delay:190\nSortie: Ruthless Stroke\nAftermath: Physical damage limit+' },
                              [26000] = { en = 'DEF:100 Haste+6%\nPhysical damage limit+9%\nPet: Accuracy+30\nPhysical damage limit+5%' },
                              [27000] = { en = 'DEF:136\nPhysical damage limit+6%' },
                              [6343] = { en = 'A soft grape rice cake.\nHP+20 STR+2 VIT+3\nAcc.+10% (Max. 80)\nAtk.+10% (Max. 50)\nPet: HP+20\nAcc.+10% (Max. 105)' } },
        items = { [6343] = { en = 'Grape Daifuku' }, [4112] = { en = 'Potion' }, [26000] = { en = 'Nyame Helm' }, [27000] = { en = "Gleti's Mask" }, [21000] = { en = 'Mandau', skill = 2, damage = 130 }, [25000] = { en = 'Centovente', skill = 2, damage = 38 } },
        skills = { [2] = { en = 'Dagger' } },
        action_messages = {
            [236] = { en = '${target} is afflicted with ${status}.' },
            [206] = { en = '${target}\'s ${status} effect wears off.' },
            [100] = { en = '${actor} uses ${ability}.' },
            [712] = { en = '${actor}: Accuracy ${number} / Attack ${number}' },
            [713] = { en = '${actor}: Sub-weapon Accuracy ${number} / Attack ${number}' },
            [714] = { en = '${actor}: Ranged Accuracy ${number} / Ranged Attack ${number}' },
            [731] = { en = '${actor}: Evasion ${number} / Defense ${number}' },
        },
    }
end
package.preload['packets'] = function()
    return { parse = function(dir, data)
        if dir == 'incoming' and type(data) == 'table' then return data end
        if dir == 'incoming' then return { Attack = 3456 } end
        return { Category = 7, Param = 36 }
    end }
end
package.preload['socket'] = function()
    return { gettime = function() return now end, dns = { toip = function(h) return '127.0.0.1' end },
             select = function(_, w) return nil, w end,
             tcp = function()
                 local conn = { wire = '', reads = 0 }
                 requests[#requests + 1] = conn
                 function conn:settimeout() end
                 function conn:connect() return nil, 'timeout' end
                 function conn:send(data, i) conn.wire = conn.wire .. data:sub(i); return #data end
                 function conn:receive()
                     conn.reads = conn.reads + 1
                     if conn.reads < 2 then return nil, 'timeout', '' end
                     if conn.wire:find('^GET [^ ]*/api/rules.txt') then return nil, 'closed', 'HTTP/1.1 200 OK\r\n\r\n' .. rules_reply end
                     if conn.wire:find('^GET [^ ]*/api/addon.lua') then return nil, 'closed', 'HTTP/1.1 200 OK\r\n\r\n' .. addon_reply end
                     if conn.wire:find('^GET [^ ]*/api/profiles.txt') then return nil, 'closed', 'HTTP/1.1 200 OK\r\n\r\n' .. profiles_reply end
                     return nil, 'closed', 'HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n\r\n{}'
                 end
                 function conn:close() end
                 return conn
             end,
             udp = function() return { settimeout = function() end, sendto = function() return 1 end } end }
end

local tps = {}
local mobs = {
    [1] = { id = 1, name = 'Kalali', is_npc = false, spawn_type = 13 },
    [2] = { id = 2, name = 'Rdm', is_npc = false, spawn_type = 13 },
    [3] = { id = 3, name = 'Geo', is_npc = false, spawn_type = 13, pet_index = 777 },
    [4] = { id = 4, name = 'Dnc', is_npc = false, spawn_type = 13 },
    [5] = { id = 5, name = 'Cor', is_npc = false, spawn_type = 13 },
    [500] = { id = 500, name = 'Aminon', is_npc = true, spawn_type = 16, hpp = 90 },
}
windower = {
    addon_path = out_dir .. '/',
    register_event = function(...) local a = { ... }; for i = 1, #a - 1 do handlers[a[i]] = a[#a] end end,
    add_to_chat = function(_, text) chat[#chat + 1] = text end,
    send_command = function(text) commands[#commands + 1] = text end,
    dir_exists = function(p) local f = io.open(p .. '.probe', 'w'); if f then f:close(); os.remove(p .. '.probe'); return true end; return false end,
    create_dir = function(p) os.execute('mkdir -p "' .. p .. '"') end,
    chat = { input = function(text) inputs[#inputs + 1] = text; handlers['outgoing text'](text) end },
    ffxi = {
        get_player = function() return { id = 1, name = 'Kalali', main_job = 'RDM', sub_job = 'NIN', status = 1,
                                         vitals = { tp = 1000 }, buffs = buffs } end,
        get_party = function() return { p0 = { mob = mobs[1], tp = 500 }, p1 = { mob = mobs[2], tp = tps[2] or 0 }, p2 = { mob = mobs[3], tp = 0 },
                                        p3 = { mob = mobs[4], tp = tps[4] or 0 }, p4 = { mob = mobs[5], tp = 0 } } end,
        get_mob_by_id = function(id) return mobs[id] end,
        get_mob_by_index = function(index) return index == 777 and luopan or nil end,
        get_mob_by_target = function() return mobs[500] end,
        get_info = function() return { zone = 133 } end,
        get_items = function(a, b) if a == 'equipment' then return { main = 3, main_bag = 8, sub = 5, sub_bag = 8, head = 4, head_bag = 8 } end
                                   return { id = b == 3 and 21000 or (b == 5 and 25000) or (b == 7 and 27000) or 26000 } end,
    },
}
_addon = {}
dofile(addon_file)
handlers['load']()
local function frames(seconds) local steps = math.floor(seconds / 0.25)
    for _ = 1, steps do now = now + 0.25; handlers['prerender']() end end
local function act(t) handlers['action'](t) end
local function melee(dmg) act({ actor_id = 1, category = 1, param = 0, targets = { { id = 500,
    actions = { { message = 1, param = dmg, animation = 0 } } } } }) end
local function checkparam_reply(main, sub)
    local b1 = handlers['incoming chunk'](0x029, { Message = 712, Actor = 1, ['Param 1'] = main, ['Param 2'] = 3456 })
    local b2 = handlers['incoming chunk'](0x029, { Message = 713, Actor = 1, ['Param 1'] = sub, ['Param 2'] = 3300 })
    local b3 = handlers['incoming chunk'](0x029, { Message = 731, Actor = 1, ['Param 1'] = 1200, ['Param 2'] = 1500 })
    return b1, b2, b3
end
local function last_row() local f = io.open(state_csv()); local last; for l in f:lines() do last = l end; f:close(); return last end
function state_csv() local p = io.popen('ls ' .. out_dir .. '/data/logs/*.csv'); local n = p:read('*l'); p:close(); return n end
local function field(line, name)
    local header = io.open(state_csv()):read('*l')
    local cols, vals = {}, {}
    for c in header:gmatch('[^,]+') do cols[#cols + 1] = c end
    local i, pos = 1, 1
    while pos <= #line + 1 do
        local value
        if line:sub(pos, pos) == '"' then
            local close = pos + 1
            while true do local q = line:find('"', close, true); if line:sub(q + 1, q + 1) == '"' then close = q + 2 else close = q; break end end
            value = line:sub(pos + 1, close - 1):gsub('""', '"'); pos = close + 2
        else
            local comma = line:find(',', pos, true) or (#line + 1)
            value = line:sub(pos, comma - 1); pos = comma + 1
        end
        vals[i] = value; i = i + 1
    end
    for k, c in ipairs(cols) do if c == name then return vals[k] end end
end

-- 1. Engaged in a new buff/gear state: autocheck runs once it has settled, output hidden
frames(1)
check(#inputs == 0, 'no /checkparam before the state settles')
frames(3)
check(inputs[1] == '/checkparam <me>', 'autocheck sends /checkparam after settling')
local b1, b2, b3 = checkparam_reply(1612, 1588)
check(b1 and b2 and b3, 'checkparam result packets are hidden from chat')
melee(812)
check(field(last_row(), 'accuracy') == '1612' and field(last_row(), 'acc_sub') == '1588', 'melee row carries measured accuracy')
frames(30)
check(#inputs == 1, 'no repeat /checkparam while the state is unchanged')

-- 2. March lands: unknown state, rows get no accuracy until measured
buffs = { 33, 214 }
frames(1)
melee(820)
check(field(last_row(), 'accuracy') == '', 'new buff state: accuracy blank, not stale')
frames(4)
check(inputs[2] == '/checkparam <me>', 'autocheck measures the new state')
checkparam_reply(1650, 1626)
melee(825)
check(field(last_row(), 'accuracy') == '1650', 'new state measured')

-- 3. March drops: previous state restored from memory without a new check
buffs = { 33 }
frames(1)
melee(830)
check(field(last_row(), 'accuracy') == '1612', 'returning to a known state reuses its accuracy')
frames(30)
check(#inputs == 2, 'no /checkparam for a remembered state')

-- 4. Manual /checkparam typed by the player: chat text parsed, shown (not hidden)
buffs = { 33, 214, 214 }
frames(1)
handlers['outgoing text']('/checkparam <me>')
local hidden = handlers['incoming text']('Kalali: Accuracy 1,701 / Attack 3,456  Sub-weapon Accuracy 1,677')
check(not hidden, 'manual check output stays visible')
melee(835)
check(field(last_row(), 'accuracy') == '1701' and field(last_row(), 'acc_sub') == '1677', 'chat text fallback parsed')

-- 5. Saboteur then Distract III
act({ actor_id = 2, category = 6, param = 36, targets = { { id = 2, actions = { { message = 100, param = 0 } } } } })
act({ actor_id = 2, category = 4, param = 843, targets = { { id = 500, actions = { { message = 236, param = 148 } } } } })
melee(840)
check(field(last_row(), 'mob_status'):find('Distract III+Saboteur', 1, true), 'Distract III tagged with Saboteur')

-- 6. Box Step: status message with a daze level, then a step without a status message
act({ actor_id = 4, category = 14, param = 202, targets = { { id = 500, actions = { { message = 236, param = 386 } } } } })
melee(845)
check(field(last_row(), 'mob_status'):find('Box Step lv3', 1, true), 'daze level read from status name')
act({ actor_id = 4, category = 14, param = 202, targets = { { id = 500, actions = { { message = 100, param = 4 } } } } })
melee(846)
check(field(last_row(), 'mob_status'):find('Box Step lv4', 1, true), 'daze level read from step param')
frames(61)
melee(847)
check(not field(last_row(), 'mob_status'):find('Box Step', 1, true), 'daze expires after a minute without a step')

-- 7. Bolster then Geo-Frailty: tag lives with the luopan
act({ actor_id = 3, category = 6, param = 244, targets = { { id = 3, actions = { { message = 100, param = 0 } } } } })
act({ actor_id = 3, category = 4, param = 799, targets = { { id = 500, actions = { { message = 100, param = 0 } } } } })
luopan = { name = 'Luopan', hpp = 100 }
frames(2)
melee(850)
check(field(last_row(), 'mob_status'):find('Geo-Frailty+Bolster', 1, true), 'Geo-Frailty tagged with Bolster')
luopan = { name = 'Luopan', hpp = 0 }
frames(2)
melee(851)
check(not field(last_row(), 'mob_status'):find('Geo-Frailty', 1, true), 'bubble removed when the luopan dies')

-- 8. Dia III then Light Shot; Dia wearing off clears both
act({ actor_id = 2, category = 4, param = 25, targets = { { id = 500, actions = { { message = 236, param = 134 } } } } })
act({ actor_id = 5, category = 6, param = 132, targets = { { id = 500, actions = { { message = 100, param = 0 } } } } })
melee(860)
local tags = field(last_row(), 'mob_status')
check(tags:find('Dia III', 1, true) and tags:find('Light Shot', 1, true), 'Dia III and Light Shot tagged')
handlers['action message'](0, 500, 0, 0, 206, 134)
melee(861)
check(field(last_row(), 'mob_status') == 'Distract III+Saboteur', 'Dia wear-off clears Dia and Light Shot')

-- 9. Dia II reported as damage (message 2) is still tagged, and expires after 120 s
act({ actor_id = 2, category = 4, param = 24, targets = { { id = 500, actions = { { message = 2, param = 31 } } } } })
melee(865)
check(field(last_row(), 'mob_status'):find('Dia II', 1, true), 'Dia II tagged from its damage message')
frames(121)
melee(866)
check(not field(last_row(), 'mob_status'):find('Dia', 1, true), 'Dia II expires after 120 s')
handlers['incoming chunk'](0x061, { Attack = 3456 })
melee(870)
check(field(last_row(), 'main_weapon') == 'Mandau' and field(last_row(), 'main_dmg') == '130', 'main weapon and DMG logged')
check(field(last_row(), 'sub_weapon') == 'Centovente' and field(last_row(), 'sub_dmg') == '38', 'sub weapon and DMG logged')

-- 10. Party melee is totalled, not logged per swing
local function count_rows() local n = 0; for _ in io.lines(state_csv()) do n = n + 1 end; return n end
frames(31)
local before = count_rows()
for i = 1, 20 do act({ actor_id = 4, category = 1, param = 0, targets = { { id = 500,
    actions = { { message = (i % 5 == 0) and 15 or ((i % 4 == 0) and 67 or 1), param = (i % 5 == 0) and 0 or 100 + i, animation = 0 } } } } }) end
check(count_rows() == before, 'party swings write no rows as they happen')
frames(31)
check(count_rows() == before + 1, 'one total row is written after 30 s')
local row = last_row()
check(field(row, 'kind') == 'party_melee' and field(row, 'actor') == 'Dnc' and field(row, 'is_me') == '0', 'total row names the party member')
check(field(row, 'damage') == '1760' and field(row, 'crit') == '4', 'total row carries summed damage and crits')
check(field(row, 'detail'):find('swings=20;hits=16;best=119', 1, true), 'total row carries swings, hits and best hit')
frames(31)
check(count_rows() == before + 1, 'nothing more is written when nobody swings')

-- 11. Magic, skillchains, added effects and pets are totalled by source
local function rows_since(n) local out, i = {}, 0; for l in io.lines(state_csv()) do i = i + 1; if i > n then out[#out + 1] = l end end; return out end
local function find_row(list, actor, source) for _, l in ipairs(list) do
    if field(l, 'actor') == actor and field(l, 'detail'):find('source=' .. source, 1, true) then return l end end end
luopan = { id = 900, name = 'Luopan', is_npc = true, spawn_type = 14 }
mobs[900] = luopan
handlers['zone change']()
frames(31)
before = count_rows()
act({ actor_id = 2, category = 4, param = 25, targets = { { id = 500, actions = { { message = 2, param = 5000 } } } } })
act({ actor_id = 2, category = 4, param = 25, targets = { { id = 500, actions = { { message = 252, param = 7000 } } } } })
act({ actor_id = 4, category = 3, param = 36, targets = { { id = 500, actions = { { message = 185, param = 20000,
    has_add_effect = true, add_effect_message = 288, add_effect_param = 9000 } } } } })
act({ actor_id = 1, category = 1, param = 0, targets = { { id = 500, actions = { { message = 1, param = 300, animation = 0,
    has_add_effect = true, add_effect_message = 163, add_effect_param = 30 } } } } })
act({ actor_id = 900, category = 1, param = 0, targets = { { id = 500, actions = { { message = 1, param = 55 } } } } })
act({ actor_id = 2, category = 4, param = 843, targets = { { id = 500, actions = { { message = 236, param = 148 } } } } })
frames(31)
local new = rows_since(before)
local magic, sc, added, pet = find_row(new, 'Rdm', 'magic'), find_row(new, 'Dnc', 'skillchain'), find_row(new, 'Kalali', 'added'), find_row(new, 'Geo', 'pet')
check(magic and field(magic, 'kind') == 'party_damage' and field(magic, 'damage') == '12000', 'spell damage is totalled (a debuff spell adds nothing)')
check(field(magic, 'target_hpp') == '90' and field(magic, 'v') == '8', 'total rows carry the monster HP% and the schema version')
check(sc and field(sc, 'damage') == '9000', 'skillchain damage is credited to whoever closed it')
check(added and field(added, 'damage') == '30' and field(added, 'is_me') == '1', 'my enspell damage is totalled')
check(pet and field(pet, 'damage') == '55', 'pet damage goes under its owner')

-- food
before = count_rows()
act({ actor_id = 1, category = 5, param = 4112, targets = { { id = 1, actions = { { message = 0, param = 0 } } } } })
frames(8)
check(#rows_since(before) == 0 or not rows_since(before)[1]:find('food', 1, true), 'a potion is not logged as food')
act({ actor_id = 1, category = 5, param = 6343, targets = { { id = 1, actions = { { message = 0, param = 0 } } } } })
buffs = { 33, 251 }
frames(8)
local food
for _, l in ipairs(rows_since(before)) do if field(l, 'kind') == 'food' then food = l end end
check(food and field(food, 'detail'):find('^Grape Daifuku|A soft grape rice cake. / HP%+20 STR%+2 VIT%+3 / Acc.%+10%% %(Max. 80%)'), 'eating logs the food with its stats text')
check(field(food, 'is_me') == '1' and field(food, 'buffs'):find('Food', 1, true), 'the food row is mine and has the Food status')
before = count_rows(); frames(40)
local again = 0
for _, l in ipairs(rows_since(before)) do if field(l, 'kind') == 'food' then again = again + 1 end end
check(again == 0, 'it is logged once, not every tick')
handlers['zone change'](); frames(8)
again = 0
for _, l in ipairs(rows_since(before)) do if field(l, 'kind') == 'food' then again = again + 1 end end
check(again <= 1, 'at most once more after a zone change')
buffs = { 33 }; frames(8)

-- names on totals, attack rounds, party TP
frames(31); before = count_rows()
tps[2] = 1450; frames(2); tps[2] = 2100; frames(2)
act({ actor_id = 2, category = 3, param = 36, targets = { { id = 500, actions = { { message = 185, param = 30000 } } } } })
frames(1); tps[2] = 150; frames(4)
act({ actor_id = 2, category = 3, param = 36, targets = { { id = 500, actions = { { message = 185, param = 20000 } } } } })
act({ actor_id = 2, category = 4, param = 164, targets = { { id = 500, actions = { { message = 2, param = 21000 } } } } })
act({ actor_id = 4, category = 3, param = 36, targets = { { id = 500, actions = { { message = 185, param = 20000,
    has_add_effect = true, add_effect_message = 288, add_effect_param = 9000 } } } } })
for i = 1, 3 do act({ actor_id = 4, category = 1, param = 0, targets = { { id = 500, actions = {
    { message = 1, param = 200, animation = 0 }, { message = 1, param = 210, animation = 0,
      has_add_effect = (i == 1), add_effect_message = 163, add_effect_param = 44 } } } } }) end
buffs = { 33, 96 }
act({ actor_id = 1, category = 1, param = 0, targets = { { id = 500, actions = { { message = 1, param = 300, animation = 0,
    has_add_effect = true, add_effect_message = 163, add_effect_param = 77 } } } } })
frames(31)
local got = rows_since(before)
local function has(actor, pattern) for _, l in ipairs(got) do
    if field(l, 'actor') == actor and field(l, 'detail'):find(pattern, 1, true) then return l end end end
local ws_tp = {}
for _, l in ipairs(got) do if field(l, 'kind') == 'ws' and field(l, 'actor') == 'Rdm' then ws_tp[#ws_tp + 1] = field(l, 'tp') end end
check(ws_tp[1] == '2100' and ws_tp[2] == '', "a party member's weapon skill carries the highest TP seen before it, and not the TP still showing after one")
check(has('Rdm', 'source=magic') and has('Rdm', 'name=Thunder VI'), 'spell damage is totalled under the spell name')
check(has('Dnc', 'source=skillchain') and has('Dnc', 'name=Light'), 'skillchain damage carries the skillchain name')
local swings = has('Dnc', 'source=melee')
check(swings and field(swings, 'detail'):find('swings=6;hits=6', 1, true) and field(swings, 'detail'):find('rounds=3', 1, true), 'melee totals count attack rounds as well as swings')
check(has('Kalali', 'name=Enthunder') and field(has('Kalali', 'name=Enthunder'), 'damage') == '77', 'my enspell damage is named after the enspell')
check(has('Dnc', 'name=Unclassified') and field(has('Dnc', 'name=Unclassified'), 'damage') == '44', "someone else's added effect is kept as unclassified")
check(field(swings, 'v') == '8', 'rows are the current schema')
buffs = { 33 }
local mine
for l in io.lines(state_csv()) do if field(l, 'kind') == 'melee' and field(l, 'actor') == 'Kalali' then mine = l end end
check(mine and field(mine, 'tp') == '1000', 'my own swings carry my TP')
-- healing done and damage taken
frames(31); before = count_rows()
act({ actor_id = 2, category = 4, param = 164, targets = { { id = 4, actions = { { message = 7, param = 450 } } } } })       -- Rdm cures Dnc
act({ actor_id = 2, category = 4, param = 164, targets = { { id = 4, actions = { { message = 7, param = 300 } } } } })
act({ actor_id = 1, category = 6, param = 202, targets = { { id = 1, actions = { { message = 122, param = 120 } } } } })    -- I heal myself with an ability
act({ actor_id = 500, category = 1, param = 0, targets = { { id = 4, actions = { { message = 1, param = 800, reaction = 8 },
    { message = 1, param = 300, reaction = 12 }, { message = 15, param = 0, reaction = 1 }, { message = 70, param = 0, reaction = 2 },
    { message = 31, param = 1 } } } } })                                                                                    -- Aminon swings at Dnc
act({ actor_id = 500, category = 4, param = 164, targets = { { id = 1, actions = { { message = 2, param = 1500 } } },
                                                               { id = 4, actions = { { message = 2, param = 1400 } } } } })   -- and casts on two of us
frames(31)
got = rows_since(before)
local function kind_row(kind, actor, pattern) for _, l in ipairs(got) do
    if field(l, 'kind') == kind and field(l, 'actor') == actor and field(l, 'detail'):find(pattern, 1, true) then return l end end end
local heal = kind_row('party_heal', 'Rdm', 'to=Dnc')
check(heal and field(heal, 'damage') == '750' and field(heal, 'detail'):find('name=Thunder VI', 1, true) and field(heal, 'target') == '',
      'healing is totalled per healer, spell and who was healed')
check(kind_row('party_heal', 'Kalali', 'to=Kalali') and field(kind_row('party_heal', 'Kalali', 'to=Kalali'), 'damage') == '120', 'healing yourself counts too')
local took = kind_row('party_taken', 'Dnc', 'source=melee')
check(took and field(took, 'damage') == '1100' and field(took, 'target') == 'Aminon', 'damage taken is totalled per character and monster')
check(field(took, 'detail'):find('swings=5;hits=2;best=800', 1, true) and field(took, 'detail'):find('blocked=1;evaded=1;parried=1;shadows=1', 1, true),
      'with what was blocked, evaded, parried and absorbed by shadows')
local spell = kind_row('party_taken', 'Kalali', 'source=magic')
check(spell and field(spell, 'damage') == '1500' and field(spell, 'is_me') == '1' and field(spell, 'detail'):find('name=Thunder VI', 1, true), "a monster's spell on me is taken damage, named")
-- the in-game box: the monster, its weaknesses and strengths, and which set to use
local plain = function() return (hud_text:gsub('\\cs%(%d+,%d+,%d+%)', ''):gsub('\\cr', '')) end
frames(2)
check(plain():find('^Aminon\nStill Learning This One$'), 'the box says so when a monster has no profile yet')
local function profile(def, eva, weak, strong)
    profiles_reply = table.concat({ 'Aminon', def, eva, '', '0.0', '1', 'Dia II=-15.80', '', '', weak, strong }, '\t') .. '\n'
    handlers['addon command']('profiles'); frames(8)
end
profile('100.0', '1000.0', '', 'Ranged -95%, All Elements -30 to -95%')
check(plain():find('\nChecking\nWeapon Skill Once to Check Attack', 1, true), 'before a weapon skill it asks for one')
checkparam_reply(1612, 1588)
handlers['outgoing chunk'](0x01A, 'ws')
act({ actor_id = 1, category = 3, param = 36, targets = { { id = 500, actions = { { message = 185, param = 20000 } } } } })
frames(2)
print(plain())
check(not plain():find('DEF', 1, true) and not plain():find('Dia', 1, true), 'it no longer lists DEF or the debuffs on the monster')
check(plain():find('\nWeak: None Listed\nStrong: Ranged -95%, All Elements -30 to -95%\n', 1, true), "it shows the bestiary's weaknesses and strengths")
check(plain():find("\nHighBuff\nGear's 19% PDL All Counts, Room for ", 1, true) and not plain():find('  ', 1, true),
      'capped Attack: HighBuff, and the damage limit the set lists (not what sits under an aftermath or belongs to a pet) all counts')
profile('875.0', '1000.0', '', '')
check(plain():find("\nHighBuff\nOnly 10% of Gear's 19% PDL Counts", 1, true), 'more damage limit worn than the Attack can use is said so')
profile('5000.0', '1000.0', 'Piercing +25%', '')
check(plain():find('\nWeak: Piercing +25%\nStrong: None Listed\n', 1, true) and plain():find('\nMore Attack (Match)\n', 1, true)
      and plain():find("Attack Under the Cap, Gear's 19% PDL Idle", 1, true), 'Attack under the cap: more Attack, and the damage limit is idle')
handlers['addon command']('acc', '1612', '1588')
profile('5000.0', '3000.0', '', '')
print(plain())
check(not plain():find('Weak', 1, true) and plain():find('\nMore Accuracy (Acc)\n', 1, true) and plain():find('Accuracy Short, ', 1, true),
      'Accuracy short: more Accuracy, and nothing about weaknesses when the bestiary lists none')
profile('5000.0', '3000.0', 'None Listed', 'None Listed')
check(plain():find('^Aminon\nNo Weaknesses or Strengths Listed\nMore Accuracy', 1, false), 'a monster listed as normal to everything gets one line saying so')
check(hud_text:find('\\cs(', 1, true), 'the lines are coloured')
-- gear sets: every row of mine says which set it was made in, and each set is described once
local sets, described, helm = {}, 0, nil
for l in io.lines(state_csv()) do
    if field(l, 'kind') == 'gearset' then sets[#sets + 1] = l end
    if field(l, 'kind') == 'item' then described = described + 1; if field(l, 'detail'):find('^Nyame Helm|') then helm = l end end
end
local sig = field(mine, 'gear')
check(sig and #sig == 12 and #sets == 1 and field(sets[1], 'detail') == sig .. '|main=Mandau;sub=Centovente;head=Nyame Helm',
      'my rows carry a gear signature, and the set is described once with its pieces')
check(described == 3 and helm and field(helm, 'detail') == 'Nyame Helm|DEF:100 Haste+6% / Physical damage limit+9% / Pet: Accuracy+30 / Physical damage limit+5%',
      "each piece is described once, with the game's text for it")
-- GearSwap wraps a weapon skill in swaps: the weapon skill set, the weapon skill, then out of
-- it again, all sent before the result comes back. The set is taken at the weapon skill's packet.
local function sent(id, data) handlers['outgoing chunk'](id, data, nil, true, false) end
local piece = function(index, slot, bag) return string.char(index, slot, bag, 0) end
frames(16)                                                                       -- settled in the TP set
sent(0x051, string.char(0x51, 0x24, 0, 0, 3, 0, 0, 0) .. piece(7, 4, 8) .. piece(3, 0, 8) .. piece(5, 1, 8) .. string.rep('\0', 52))   -- a whole set at once
sent(0x01A, 'ws')
sent(0x050, string.char(0x50, 4, 0, 0) .. piece(4, 4, 8))                         -- one piece: back into the TP head
act({ actor_id = 1, category = 3, param = 36, targets = { { id = 500, actions = { { message = 185, param = 20000 } } } } })
melee(100)
local wrapped, after, masks
sets = {}
for l in io.lines(state_csv()) do
    if field(l, 'kind') == 'ws' and field(l, 'actor') == 'Kalali' then wrapped = l end
    if field(l, 'kind') == 'melee' and field(l, 'actor') == 'Kalali' then after = l end
    if field(l, 'kind') == 'gearset' then sets[#sets + 1] = l end
    if field(l, 'kind') == 'item' and field(l, 'detail'):find("^Gleti's Mask|") then masks = (masks or 0) + 1 end
end
check(field(wrapped, 'gear') ~= sig and field(after, 'gear') == sig,
      'a weapon skill wrapped in swaps is stamped with the set at its own packet, and the swing after it with the TP set')
check(#sets == 2 and field(sets[2], 'detail') == field(wrapped, 'gear') .. "|main=Mandau;sub=Centovente;head=Gleti's Mask" and masks == 1,
      'that set is described too, from the packets, though it was never worn when a result arrived')
handlers['outgoing chunk'](0x050, string.char(0x50, 4, 0, 0) .. piece(7, 4, 8), nil, true, true)   -- a swap another addon blocked never left
melee(100)
check(field(last_row(), 'gear') == sig, 'a blocked equip packet changes nothing')
frames(40)
-- who cast each song, roll and Fury on you, and everyone's job
local function last_buffs() act({ actor_id = 1, category = 1, param = 0, targets = { { id = 500, actions = { { message = 1, param = 9, animation = 0 } } } } })
    frames(2); local l = rows_since(count_rows() - 1)[1]; return ';' .. field(l, 'buffs') .. ';' end
windower.ffxi.get_party = function()
    local out = {}
    for i = 1, 5 do out['p' .. (i - 1)] = { name = mobs[i].name, mob = mobs[i], tp = 0 } end
    return out
end
before = count_rows()
handlers['incoming chunk'](0x0DD, { ID = 3, Name = mobs[3].name, ['Main job'] = 21 })
handlers['incoming chunk'](0x0DD, { ID = 77, Name = 'Stranger', ['Main job'] = 10 })
handlers['incoming chunk'](0x0DF, { ID = 5, ['Main job'] = 17 })
check(#rows_since(before) == 0, 'a job waits for the next thing the party does, so it never carries the wrong zone')
buffs = { 33, 549 }
check(last_buffs():find(';Fury;', 1, true), "Geomancy's Attack Boost is a Fury even when its cast wasn't seen")
buffs = { 33, 91 }
check(last_buffs():find(';Attack Boost;', 1, true), 'any other Attack Boost is not')
buffs = { 33, 91, 198, 317, 549 }
act({ actor_id = 3, category = 6, param = 386, targets = { { id = 3, actions = { { message = 100, param = 0 } } } } })
act({ actor_id = 3, category = 4, param = 770, targets = { { id = 1, actions = { { message = 230, param = 612 } } } } })
act({ actor_id = 2, category = 4, param = 398, targets = { { id = 1, actions = { { message = 236, param = 198 } } } } })
act({ actor_id = 5, category = 6, param = 105, targets = { { id = 1, actions = { { message = 420, param = 9 } } } } })
local named_buffs = last_buffs()
check(named_buffs:find(';Indi-Fury+Entrust;', 1, true) and named_buffs:find(';Attack Boost;', 1, true)
      and named_buffs:find(';Valor Minuet V;', 1, true) and named_buffs:find(';Chaos Roll 9;', 1, true), 'each buff is named as it was cast: ' .. named_buffs)
local cast, jobs = {}, {}
for _, l in ipairs(rows_since(before)) do
    if field(l, 'kind') == 'party_buff' then cast[#cast + 1] = field(l, 'actor') .. '=' .. field(l, 'detail') end
    if field(l, 'kind') == 'party_job' then jobs[#jobs + 1] = field(l, 'actor') .. '=' .. field(l, 'detail') end
end
table.sort(cast); table.sort(jobs)
local wanted = { mobs[3].name .. '=Indi-Fury+Entrust', mobs[2].name .. '=Valor Minuet V', mobs[5].name .. '=Chaos Roll' }
table.sort(wanted)
check(table.concat(cast, ',') == table.concat(wanted, ','), 'who cast each is logged: ' .. table.concat(cast, ','))
wanted = { mobs[3].name .. '=GEO', mobs[5].name .. '=COR' }; table.sort(wanted)
check(table.concat(jobs, ',') == table.concat(wanted, ','), "the party's jobs are logged once, and not an outsider's: " .. table.concat(jobs, ','))
buffs = { 33 }; frames(40)
local posts = 0
for _, conn in ipairs(requests) do
    local body = conn.wire:match('^POST [^ ]*/ingest/v2 .-\r\n\r\n(.*)$')
    if body then
        posts = posts + 1
        local f = io.open(('%s/post_%04d.txt'):format(out_dir, posts), 'wb'); f:write(body); f:close()
    end
end
check(posts >= 3, 'rows were uploaded in the compact format')
local said = table.concat(chat, '\n')
check(said:find('rules updated to version 99', 1, true), 'a newer ruleset from the server is taken up')
check(said:find('SortieLog 9.0.0 is available', 1, true), 'and it says when a newer addon is out')
local saved = io.open(out_dir .. '/data/rules.txt')
check(saved and saved:read('*l') == 'rules\t99', 'the ruleset is kept for next time')
-- //slog update: nothing is replaced unless the download is a newer SortieLog that compiles
local installed = out_dir .. '/SortieLog.lua'
local function slurp(path) local f = io.open(path, 'rb'); if not f then return nil end; local b = f:read('*a'); f:close(); return b end
local f = io.open(installed, 'wb'); f:write("-- the version in use\n"); f:close()
local function update(reply, ...) addon_reply = reply; handlers['addon command']('update', ...); frames(5) end
update("_addon.name = 'SortieLog'\n_addon.version = '9.0.0'\nlocal x = = 1\n")
check(slurp(installed) == "-- the version in use\n" and #commands == 0 and chat[#chat]:find("doesn't compile", 1, true),
      "a download that doesn't compile changes nothing")
update("<html>busy</html>")
check(slurp(installed) == "-- the version in use\n" and chat[#chat]:find("didn't send SortieLog.lua", 1, true),
      "something that isn't the addon changes nothing")
update("_addon.name = 'SortieLog'\n_addon.version = '0.0.1'\n")
check(slurp(installed) == "-- the version in use\n" and chat[#chat]:find('nothing to install', 1, true),
      'an older addon is not installed')
local newest = "_addon.name = 'SortieLog'\n_addon.version = '9.0.0'\nreturn 1\n"
update(newest)
check(slurp(installed) == newest and slurp(installed .. '.bak') == "-- the version in use\n"
      and commands[#commands] == 'lua reload sortielog' and chat[#chat]:find('installed 9.0.0', 1, true),
      'a newer addon is installed, the old one kept as .bak, and the addon reloaded')
update("_addon.name = 'SortieLog'\n_addon.version = '0.0.1'\nreturn 2\n", 'force')
check(slurp(installed):find('0.0.1', 1, true) and #commands == 2, '"force" installs it whatever its version')

handlers['addon command']('status')
for _, line in ipairs(chat) do print('[chat] ' .. line) end
print('ALL CHECKS PASSED')
