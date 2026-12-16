local events, timers = {}, {}
local callback, refresh
local requests = 0
local guildName = "Example Guild"
local rows = {}
local config = {}

function CreateFrame()
    return {
        RegisterEvent = function(_, event) events[event] = true end,
        SetScript = function(_, _, handler) callback = handler end,
    }
end

function IsInGuild() return guildName ~= nil end
function GetGuildInfo() return guildName end
function GetServerTime() return 1785600000 end
function GetNumGuildMembers() return #rows end
function issecretvalue(value) return value == "blocked" end
function GetGuildRosterInfo(index)
    return rows[index], nil, nil, nil, nil, nil, "member-text", "officer-text"
end

DEFAULT_CHAT_FRAME = {AddMessage = function() end}
C_GuildInfo = {GuildRoster = function() requests = requests + 1 end}
C_Timer = {
    After = function(_, handler) timers[#timers + 1] = handler end,
    NewTicker = function(_, handler) refresh = handler end,
}

local function emit(event)
    assert(events[event])
    callback(nil, event)
end

local function flush()
    local pending = timers
    timers = {}
    for _, handler in ipairs(pending) do handler() end
end

local folder = "wow_addon/ForeverRosterExport/"
assert(loadfile(folder .. "Config.lua"))("ForeverRosterExport", config)
assert(loadfile(folder .. "ForeverRosterExport.lua"))("ForeverRosterExport", config)
emit("PLAYER_LOGIN")
assert(requests == 1 and type(refresh) == "function")
assert(not ForeverRosterExportDB.lastExport)
rows = {"Example One", "blocked", "Example Two"}
emit("GUILD_ROSTER_UPDATE")
emit("GUILD_ROSTER_UPDATE")
assert(#timers == 1)
flush()
local saved = ForeverRosterExportDB.lastExport
assert(saved.guildName == "Example Guild" and saved.reportedMembers == 3)
assert(#saved.characters == 2 and saved.characters[2].name == "Example Two")
assert(saved.characters[1].note == nil and saved.characters[1].officerNote == nil)
config.includeMemberNotes = true
refresh()
assert(requests == 2)
emit("GUILD_ROSTER_UPDATE")
flush()
assert(ForeverRosterExportDB.lastExport.characters[1].note == "member-text")
assert(ForeverRosterExportDB.lastExport.characters[1].officerNote == nil)
saved = ForeverRosterExportDB.lastExport
emit("GUILD_ROSTER_UPDATE")
guildName = "Different Guild"
emit("PLAYER_GUILD_UPDATE")
assert(requests == 3)
flush()
assert(ForeverRosterExportDB.lastExport == saved)
rows = {}
emit("GUILD_ROSTER_UPDATE")
flush()
assert(ForeverRosterExportDB.lastExport == saved)
print("Forever roster addon contracts passed.")
