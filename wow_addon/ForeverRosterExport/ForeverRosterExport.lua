-- Capture the readable Forever roster during normal play.
local _, config = ...
local frame = CreateFrame("Frame")
local active = false
local queued = false
local captured = false
local lastRequestGuild

local function accessible(value)
    if type(issecretvalue) == "function" and issecretvalue(value) then
        return false
    end
    return type(canaccessvalue) ~= "function" or canaccessvalue(value)
end

local function text(value)
    if accessible(value) and type(value) == "string" then
        return value
    end
end

local function guild()
    if IsInGuild() then
        local name = text(GetGuildInfo("player"))
        if name and name ~= "" then
            return name
        end
    end
end

local function collect(name)
    if guild() ~= name then
        return
    end
    local count = GetNumGuildMembers()
    if not accessible(count) or type(count) ~= "number" or count < 1 then
        return
    end

    local rows = {}
    for index = 1, count do
        local rawName, _, _, _, _, _, rawNote = GetGuildRosterInfo(index)
        local displayName = text(rawName)
        if displayName and displayName ~= "" then
            local row = {name = displayName}
            if config.includeMemberNotes then
                row.note = text(rawNote)
            end
            rows[#rows + 1] = row
        end
    end
    if #rows == 0 or guild() ~= name then
        return
    end

    local snapshot = {
        version = 1,
        guildName = name,
        exportTime = GetServerTime(),
        rosterSource = "roster_event",
        reportedMembers = count,
        characters = rows,
    }
    local db = ForeverRosterExportDB
    db.lastExport = snapshot
    db.exportsByGuild = db.exportsByGuild or {}
    for index, saved in ipairs(db.exportsByGuild) do
        if saved.guildName == name then
            table.remove(db.exportsByGuild, index)
            break
        end
    end
    table.insert(db.exportsByGuild, snapshot)
    if #db.exportsByGuild > 25 then
        table.remove(db.exportsByGuild, 1)
    end
    if not captured then
        captured = true
        DEFAULT_CHAT_FRAME:AddMessage("[Forever Roster Export] Roster captured. WoW saves it when you log out.")
    end
end

local function requestRoster()
    local name = guild()
    lastRequestGuild = name
    if not name then
        return
    end
    local request = C_GuildInfo and C_GuildInfo.GuildRoster or GuildRoster
    if type(request) == "function" then
        pcall(request)
    end
end

frame:RegisterEvent("PLAYER_LOGIN")
frame:RegisterEvent("PLAYER_GUILD_UPDATE")
frame:RegisterEvent("GUILD_ROSTER_UPDATE")
frame:SetScript("OnEvent", function(_, event)
    if event == "PLAYER_LOGIN" then
        ForeverRosterExportDB = type(ForeverRosterExportDB) == "table" and ForeverRosterExportDB or {}
        active = true
        requestRoster()
        C_Timer.NewTicker(300, requestRoster)
    elseif active and event == "PLAYER_GUILD_UPDATE" then
        if guild() ~= lastRequestGuild then
            requestRoster()
        end
    elseif active and not queued then
        local observedGuild = guild()
        if observedGuild then
            queued = true
            C_Timer.After(1, function()
                queued = false
                pcall(collect, observedGuild)
            end)
        end
    end
end)
