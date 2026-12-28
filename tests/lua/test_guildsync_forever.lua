-- Controlled API contract for the Forever notes exporter. Run from the repository root.
local ownKey = "Player-123-ABC"
local secret = {}
local function row(key, note, displayName)
    return {[1] = displayName, [7] = note, [8] = "private officer note", [17] = key}
end

local function client(options)
    local rows = options.rows or {}
    local timers, messages = {}, {}
    local event
    GuildSyncForeverDB = {}
    GuildSyncRetailDB = {}
    SlashCmdList = {}
    DEFAULT_CHAT_FRAME = {AddMessage = function(_, message) table.insert(messages, message) end}
    CreateFrame = function()
        return {
            RegisterEvent = function(_, name) assert(name == "GUILD_ROSTER_UPDATE" or name == "PLAYER_LOGIN" or name == "PLAYER_GUILD_UPDATE") end,
            SetScript = function(_, name, handler)
                assert(name == "OnEvent")
                event = handler
            end,
        }
    end
    C_Timer = {
        After = function(delay, handler) timers[delay] = handler end,
        NewTicker = function(delay, handler) timers[delay] = handler end
    }
    IsInGuild = function() return options.inGuild ~= false end
    GetGuildInfo = function()
        return options.guildReady ~= false and "Synthetic Forever Guild" or nil, nil, nil, options.realm
    end
    GetRealmName = function() return "Local Realm" end
    GetCurrentRegion = function() return options.region or 1 end
    GetNumGuildMembers = function() return #rows end
    GetGuildRosterInfo = function(index) return unpack(rows[index], 1, 17) end
    UnitGUID = function(unit) assert(unit == "player"); return ownKey end
    GetServerTime = function() return 1796845713 end
    strtrim = function(value) return value:match("^%s*(.-)%s*$") end
    issecretvalue = function(value) return value == secret end
    canaccessvalue = function(value) return value ~= secret end

    local requested = false
    local function request()
        requested = true
        if options.event then event(nil, "GUILD_ROSTER_UPDATE") end
    end
    C_GuildInfo = options.legacy and {} or {GuildRoster = request}
    GuildRoster = options.legacy and request or nil
    assert(loadfile("wow_addon/GuildSyncForever/GuildSyncForever.lua"))(
        options.retail and "GuildSyncRetail" or "GuildSyncForever"
    )

    return {
        rows = rows,
        timers = timers,
        messages = messages,
        requested = function() return requested end,
        command = options.retail and SlashCmdList.GUILDSYNCRETAIL or SlashCmdList.GUILDSYNCFOREVER,
        login = function() event(nil, "PLAYER_LOGIN") end,
        signal = function(name) event(nil, name) end,
        ready = function() options.inGuild = true; options.guildReady = true end,
    }
end

local first = client({legacy = true})
first.command("self")
assert(first.requested())
assert(not GuildSyncForeverDB.lastExport)
table.insert(first.rows, row(ownKey, "one public note"))
table.insert(first.rows, row("Player-123-OTHER", "another note"))
first.timers[3]()
local export = GuildSyncForeverDB.lastExport
assert(export.version == 2 and export.game == "forever")
assert(export.guildName == "Synthetic Forever Guild")
assert(export.rosterSource == "client_cache")
assert(export.exportTime == 1796845713 and #export.notes == 1)
assert(export.notes[1].characterKey == ownKey)
assert(export.notes[1].publicNote == "one public note")
assert(not export.notes[1].officerNote)

local event = client({event = true, rows = {
    row(ownKey, ""),
    row("Player-123-SECRET", secret),
    row("Player-123-DUPLICATE", nil),
    row("Player-123-DUPLICATE", "must be held"),
    row("Player-123-VALID", "available note"),
}})
event.command("export")
export = GuildSyncForeverDB.lastExport
assert(event.requested() and export.rosterSource == "roster_update")
assert(#export.notes == 2 and export.notes[1].publicNote == "")
assert(export.notes[2].characterKey == "Player-123-VALID")

local unavailable = client({rows = {row(ownKey, secret)}})
unavailable.command("self")
unavailable.timers[3]()
unavailable.timers[8]()
unavailable.timers[15]()
unavailable.timers[16]()
assert(not GuildSyncForeverDB.lastExport)
assert(unavailable.messages[#unavailable.messages]:find("No readable public notes", 1, true))

local automatic = client({event = true, rows = {row(ownKey, "automatic public note", "Example-Realm")}})
automatic.login()
assert(automatic.requested() and automatic.timers[300])
assert(GuildSyncForeverDB.lastExport.notes[1].publicNote == "automatic public note")
assert(GuildSyncForeverDB.lastExport.notes[1].displayName == "Example-Realm")
assert(GuildSyncForeverDB.lastExport.rosterSource == "roster_update")

local delayed = client({inGuild = false, guildReady = false, event = true, rows = {row(ownKey, "delayed note")}})
delayed.login()
assert(not delayed.requested() and not GuildSyncForeverDB.lastExport)
delayed.ready()
delayed.timers[2]()
assert(delayed.requested() and GuildSyncForeverDB.lastExport.notes[1].publicNote == "delayed note")

local delayedEvent = client({inGuild = false, event = true, rows = {row(ownKey, "guild event note")}})
delayedEvent.login()
delayedEvent.ready()
delayedEvent.signal("PLAYER_GUILD_UPDATE")
assert(GuildSyncForeverDB.lastExport.notes[1].publicNote == "guild event note")

local passive = client({inGuild = false, rows = {row(ownKey, "passive roster note")}})
passive.login()
passive.ready()
passive.signal("GUILD_ROSTER_UPDATE")
assert(not passive.requested() and GuildSyncForeverDB.lastExport.rosterSource == "roster_update")
assert(GuildSyncForeverDB.lastExport.notes[1].publicNote == "passive roster note")

print("7 Forever GuildSync Lua contracts passed")


local retail = client({
    retail = true, realm = "Home Realm", region = 3, event = true,
    rows = {row(ownKey, "Retail public note", "Example-LocalRealm")},
})
retail.login()
local retailExport = GuildSyncRetailDB.lastExport
assert(retailExport.game == "retail" and retailExport.region == "eu")
assert(retailExport.guildRealm == "Home Realm")
assert(retailExport.notes[1].publicNote == "Retail public note")
assert(not retailExport.notes[1].officerNote and not GuildSyncForeverDB.lastExport)

local sameRealm = client({retail = true, event = true, rows = {row(ownKey, "")}})
sameRealm.login()
assert(GuildSyncRetailDB.lastExport.guildRealm == "Local Realm")

local unconfigured = client({retail = true, region = 50, rows = {row(ownKey, "PTR note")}})
unconfigured.login()
assert(not GuildSyncRetailDB.lastExport)

print("3 Retail GuildSync Lua contracts passed")
