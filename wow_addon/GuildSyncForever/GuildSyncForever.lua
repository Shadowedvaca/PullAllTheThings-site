-- Shared public guild notes exporter. Setup packages this file with the
-- corresponding addon's TOC and SavedVariables name for each WoW client.
local retail = ... == "GuildSyncRetail"
local game = retail and "retail" or "forever"
local title = retail and "GuildSync Retail" or "GuildSync Forever"
local database = retail and "GuildSyncRetailDB" or "GuildSyncForeverDB"
local slash = retail and "/guildsyncretail" or "/guildsyncforever"
local slashKey = retail and "GUILDSYNCRETAIL" or "GUILDSYNCFOREVER"
local regions = {[1] = "us", [2] = "kr", [3] = "eu", [4] = "tw", [5] = "cn"}
_G[database] = _G[database] or {}

local pending
local announced = false
local active = false
local capturedGuild
local frame = CreateFrame("Frame")
frame:RegisterEvent("GUILD_ROSTER_UPDATE")
frame:RegisterEvent("PLAYER_LOGIN")
frame:RegisterEvent("PLAYER_GUILD_UPDATE")

local function say(message)
    DEFAULT_CHAT_FRAME:AddMessage("[" .. title .. "] " .. message)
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
    if not IsInGuild() then
        return
    end
    local rawName, _, _, rawRealm = GetGuildInfo("player")
    local name = text(rawName)
    if not name or name == "" then
        return
    end
    if not retail then
        return name
    end
    if not readable(rawRealm) then
        return
    end
    local realm = text(rawRealm)
    if rawRealm == nil and type(GetRealmName) == "function" then
        realm = text(GetRealmName())
    end
    local regionId = type(GetCurrentRegion) == "function" and GetCurrentRegion()
    local region = readable(regionId) and regions[regionId]
    if realm and realm ~= "" and region then
        return name, realm, region
    end
end

local function guildIdentity(name, realm, region)
    return name and (name .. "\001" .. (realm or "") .. "\001" .. (region or ""))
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
    if guildIdentity(currentGuild()) ~= ticket.guildIdentity then
        pending = nil
        return
    end
    local ok, notes = pcall(collect, ticket.onlySelf)
    if not ok or #notes == 0 then
        return
    end

    pending = nil
    if not ticket.onlySelf then
        capturedGuild = ticket.guildIdentity
    end
    local exportTime = type(GetServerTime) == "function" and GetServerTime() or time()
    local snapshot = {
        version = 2,
        game = game,
        guildName = ticket.guildName,
        guildRealm = ticket.realm,
        region = ticket.region,
        exportTime = exportTime,
        rosterSource = source,
        notes = notes,
    }
    local db = _G[database]
    db.lastExport = snapshot
    if not ticket.onlySelf then
        db.exportsByGuild = db.exportsByGuild or {}
        for index, saved in ipairs(db.exportsByGuild) do
            if guildIdentity(saved.guildName, saved.guildRealm, saved.region) == ticket.guildIdentity then
                table.remove(db.exportsByGuild, index)
                break
            end
        end
        table.insert(db.exportsByGuild, snapshot)
        if #db.exportsByGuild > 25 then
            table.remove(db.exportsByGuild, 1)
        end
    end
    if not ticket.automatic or not announced then
        say(string.format("Exported %d public notes from %s. Reload or log out to save.", #notes, source))
        announced = true
    end
end

local function requestExport(command)
    local guildName, realm, region = currentGuild()
    if not guildName then
        if command ~= "automatic" then
            say("The client did not expose the guild name or roster.")
        end
        return
    end

    local ticket = {
        guildName = guildName, realm = realm, region = region,
        guildIdentity = guildIdentity(guildName, realm, region),
        onlySelf = command == "self",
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
    local identity = guildIdentity(currentGuild())
    if pending and pending.guildIdentity ~= identity then
        pending = nil
    end
    if not pending and identity and (not onlyFirst or capturedGuild ~= identity) then
        requestExport("automatic")
    end
end

local function requestFirstExport()
    requestAutomaticExport(true)
end

frame:SetScript("OnEvent", function(_, event)
    if event == "PLAYER_LOGIN" then
        _G[database] = type(_G[database]) == "table" and _G[database] or {}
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
        local name, realm, region = currentGuild()
        local identity = guildIdentity(name, realm, region)
        if identity and capturedGuild ~= identity then
            local ticket = {
                guildName = name, realm = realm, region = region,
                guildIdentity = identity, automatic = true,
            }
            pending = ticket
            export(ticket, "roster_update")
            if pending == ticket then
                pending = nil
            end
        end
    end
end)

_G["SLASH_" .. slashKey .. "1"] = slash
SlashCmdList[slashKey] = function(message)
    local command = strtrim(message):lower()
    if command ~= "export" and command ~= "self" then
        say("Use " .. slash .. " export for readable guild notes, or " .. slash .. " self for your own note.")
        return
    end
    requestExport(command)
end
