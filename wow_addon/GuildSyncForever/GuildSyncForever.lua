-- Public guild notes export for the Forever client.
GuildSyncForeverDB = GuildSyncForeverDB or {}

local pending
local announced = false
local active = false
local capturedGuild
local frame = CreateFrame("Frame")
frame:RegisterEvent("GUILD_ROSTER_UPDATE")
frame:RegisterEvent("PLAYER_LOGIN")
frame:RegisterEvent("PLAYER_GUILD_UPDATE")

local function say(message)
    DEFAULT_CHAT_FRAME:AddMessage("[GuildSync Forever] " .. message)
end

local function readable(value)
    if type(issecretvalue) == "function" and issecretvalue(value) then
        return false
    end
    return type(canaccessvalue) ~= "function" or canaccessvalue(value)
end

local function text(value)
    if readable(value) and type(value) == "string" then
        return value
    end
end

local function currentGuild()
    if IsInGuild() then
        local name = text(GetGuildInfo("player"))
        if name and name ~= "" then
            return name
        end
    end
end

local function collect(onlySelf)
    local count = GetNumGuildMembers()
    if not readable(count) or type(count) ~= "number" then
        return {}
    end
    local ownKey = onlySelf and text(UnitGUID("player"))
    if onlySelf and not ownKey then
        return {}
    end

    local notes, seen = {}, {}
    for index = 1, count do
        local rawName, _, _, _, _, _, rawNote, _, _, _, _, _, _, _, _, _, rawKey =
            GetGuildRosterInfo(index)
        local key = text(rawKey)
        local note = text(rawNote)
        if key and key:match("^Player%-%w[%w%-]*$") and (not onlySelf or key == ownKey) then
            if seen[key] then
                notes[key] = nil
            else
                seen[key] = true
                if note ~= nil then
                    local displayName = text(rawName)
                    notes[key] = {characterKey = key, publicNote = note,
                        displayName = displayName and displayName ~= "" and displayName or nil}
                end
            end
        end
    end

    local result = {}
    for _, note in pairs(notes) do
        table.insert(result, note)
    end
    table.sort(result, function(a, b) return a.characterKey < b.characterKey end)
    return result
end

local function export(ticket, source)
    if pending ~= ticket then
        return
    end
    if currentGuild() ~= ticket.guildName then
        pending = nil
        return
    end
    local ok, notes = pcall(collect, ticket.onlySelf)
    if not ok or #notes == 0 then
        return
    end

    pending = nil
    if not ticket.onlySelf then
        capturedGuild = ticket.guildName
    end
    local exportTime = type(GetServerTime) == "function" and GetServerTime() or time()
    GuildSyncForeverDB.lastExport = {
        version = 2,
        game = "forever",
        guildName = ticket.guildName,
        exportTime = exportTime,
        rosterSource = source,
        notes = notes,
    }
    if not ticket.automatic or not announced then
        say(string.format("Exported %d public notes from %s. Reload or log out to save.", #notes, source))
        announced = true
    end
end

local function requestExport(command)
    local guildName = currentGuild()
    if not guildName then
        if command ~= "automatic" then
            say("The client did not expose the guild name or roster.")
        end
        return
    end

    local ticket = {
        guildName = guildName, onlySelf = command == "self",
        sawEvent = false, automatic = command == "automatic",
    }
    pending = ticket
    local request = C_GuildInfo and C_GuildInfo.GuildRoster
    if type(request) ~= "function" then
        request = GuildRoster
    end
    if type(request) == "function" then
        pcall(request)
    end

    for _, delay in ipairs({3, 8, 15}) do
        C_Timer.After(delay, function()
            export(ticket, ticket.sawEvent and "roster_update" or "client_cache")
        end)
    end
    C_Timer.After(16, function()
        if pending == ticket then
            pending = nil
            if not ticket.automatic then
                say("No readable public notes arrived. Check your guild roster and retry.")
            end
        end
    end)
end

local function requestAutomaticExport(onlyFirst)
    local name = currentGuild()
    if pending and pending.guildName ~= name then
        pending = nil
    end
    if not pending and name and (not onlyFirst or capturedGuild ~= name) then
        requestExport("automatic")
    end
end

local function requestFirstExport()
    requestAutomaticExport(true)
end

frame:SetScript("OnEvent", function(_, event)
    if event == "PLAYER_LOGIN" then
        GuildSyncForeverDB = type(GuildSyncForeverDB) == "table" and GuildSyncForeverDB or {}
        active = true
        requestFirstExport()
        for _, delay in ipairs({2, 7, 21, 35, 60}) do
            C_Timer.After(delay, requestFirstExport)
        end
        C_Timer.NewTicker(300, function() requestAutomaticExport(false) end)
    elseif event == "PLAYER_GUILD_UPDATE" then
        if active then
            requestFirstExport()
        end
    elseif pending then
        pending.sawEvent = true
        export(pending, "roster_update")
    elseif active then
        local name = currentGuild()
        if name and capturedGuild ~= name then
            local ticket = {guildName = name, automatic = true}
            pending = ticket
            export(ticket, "roster_update")
            if pending == ticket then
                pending = nil
            end
        end
    end
end)

SLASH_GUILDSYNCFOREVER1 = "/guildsyncforever"
SlashCmdList.GUILDSYNCFOREVER = function(message)
    local command = strtrim(message):lower()
    if command ~= "export" and command ~= "self" then
        say("Use /guildsyncforever export for readable guild notes, or /guildsyncforever self for your own note.")
        return
    end
    requestExport(command)
end
