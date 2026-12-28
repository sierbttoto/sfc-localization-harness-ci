-- MesenCE 2.2.1 headless trace probe. Synthetic ROM only.
local outputDir = os.getenv("SUGORO_PROBE_OUT")
if type(outputDir) ~= "string" or outputDir == "" then
  emu.log("PROBE_FAIL: SUGORO_PROBE_OUT is missing")
  emu.stop(2)
  return
end

local function writeText(name, content)
  local f, err = io.open(outputDir .. "/" .. name, "w")
  if not f then error("Cannot open output " .. name .. ": " .. tostring(err)) end
  f:write(content)
  f:close()
end

local info = emu.getRomInfo()
local romName = (info and info.name) or ""
if not romName:find("synthetic%-sugoro%-mesence%-probe") then
  writeText("probe-result.txt", "FAIL: wrong ROM loaded: " .. romName .. "\n")
  emu.stop(3)
  return
end

local dataFolderOk, scriptDataFolder = pcall(emu.getScriptDataFolder)
if not dataFolderOk or type(scriptDataFolder) ~= "string" or scriptDataFolder == "" then
  writeText("probe-result.txt", "FAIL: emu.getScriptDataFolder unavailable; enable script I/O\n")
  emu.stop(11)
  return
end
local scriptDataFile, scriptDataError = io.open(scriptDataFolder .. "/headless-probe-write-check.txt", "w")
if not scriptDataFile then
  writeText("probe-result.txt", "FAIL: cannot write to Mesen LuaScriptData folder: " .. tostring(scriptDataError) .. "\n")
  emu.stop(12)
  return
end
scriptDataFile:write("MesenCE LuaScriptData I/O PASS\\n")
scriptDataFile:close()

local size = emu.getScreenSize()
local state = emu.getState()
local cpu = emu.getCpuState(emu.cpuType.snes)
local memory = {
  wram = emu.getMemorySize(emu.memType.snesWorkRam),
  vram = emu.getMemorySize(emu.memType.snesVideoRam),
  cgram = emu.getMemorySize(emu.memType.snesCgRam)
}

local messageIds = { [0x7000] = true }
local seenMessage = false
local wramWriteEvents = 0
local lastWramWriteAddress = -1
local lastWramWriteValue = -1
local execEvents = 0
local watchedExec = {
  [0x088073] = true,
  [0x088281] = true,
  [0x0883EA] = true,
  [0x0089E9] = true
}
local seenExec = {}

emu.addMemoryCallback(function(address, value)
  wramWriteEvents = wramWriteEvents + 1
  lastWramWriteAddress = address
  lastWramWriteValue = value
end, emu.callbackType.write, 0x18B3, 0x18C5,
   emu.cpuType.snes, emu.memType.snesWorkRam)

for address in pairs(watchedExec) do
  emu.addMemoryCallback(function(pc)
    execEvents = execEvents + 1
    seenExec[pc] = (seenExec[pc] or 0) + 1
  end, emu.callbackType.exec, address, address,
     emu.cpuType.snes, emu.memType.snesMemory)
end

local startFrames = 0
local endFrames = 0
local screenshotSaved = false
local lastSnapshot = {}

local function onStartFrame()
  startFrames = startFrames + 1
  local snapshot = {
    messageId = emu.read16(0x18B3, emu.memType.snesWorkRam),
    style = emu.read(0x18B5, emu.memType.snesWorkRam),
    cell = emu.read(0x18B7, emu.memType.snesWorkRam),
    glyphSpecial = emu.read16(0x18C3, emu.memType.snesWorkRam),
    glyphNormal = emu.read16(0x18C5, emu.memType.snesWorkRam)
  }
  lastSnapshot = snapshot
  if messageIds[snapshot.messageId] then seenMessage = true end
end

local function onEndFrame()
  endFrames = endFrames + 1
  if not screenshotSaved and endFrames >= 2 then
    if not seenMessage or lastSnapshot.messageId ~= 0x7000 then
      writeText("probe-result.txt", "FAIL: target message $7000 not detected\n")
      emu.stop(10)
      return
    end
    if wramWriteEvents < 6 then
      writeText("probe-result.txt", "FAIL: expected at least six WRAM writes, got " .. tostring(wramWriteEvents) .. "\n")
      emu.stop(8)
      return
    end
    for address in pairs(watchedExec) do
      if not seenExec[address] then
        writeText("probe-result.txt", "FAIL: missing CPU exec callback at $" .. string.format("%06X", address) .. "\n")
        emu.stop(9)
        return
      end
    end

    local png = emu.takeScreenshot()
    if type(png) ~= "string" or #png < 32 or string.sub(png, 1, 8) ~= "\137PNG\r\n\26\n" then
      writeText("probe-result.txt", "FAIL: takeScreenshot returned invalid PNG bytes\n")
      emu.stop(4)
      return
    end
    local f, err = io.open(outputDir .. "/mesence-synthetic-frame.png", "wb")
    if not f then
      writeText("probe-result.txt", "FAIL: could not write PNG: " .. tostring(err) .. "\n")
      emu.stop(6)
      return
    end
    f:write(png)
    f:close()
    screenshotSaved = true

    local execLines = {}
    for address in pairs(watchedExec) do
      execLines[#execLines + 1] = string.format("%06X:%d", address, seenExec[address] or 0)
    end
    table.sort(execLines)

    writeText("probe-result.txt",
      "PASS\n" ..
      "rom=" .. romName .. "\n" ..
      "sha1=" .. tostring(info.fileSha1Hash or "") .. "\n" ..
      "script_data_folder_io=PASS\n" ..
      "screen=" .. tostring(size.width) .. "x" .. tostring(size.height) .. "\n" ..
      "start_frames=" .. tostring(startFrames) .. "\n" ..
      "end_frames=" .. tostring(endFrames) .. "\n" ..
      "message_id=" .. string.format("%04X", lastSnapshot.messageId) .. "\n" ..
      "style=" .. string.format("%02X", lastSnapshot.style) .. "\n" ..
      "cell=" .. tostring(lastSnapshot.cell) .. "\n" ..
      "glyph_special=" .. string.format("%04X", lastSnapshot.glyphSpecial) .. "\n" ..
      "glyph_normal=" .. string.format("%04X", lastSnapshot.glyphNormal) .. "\n" ..
      "wram=" .. tostring(memory.wram) .. "\n" ..
      "vram=" .. tostring(memory.vram) .. "\n" ..
      "cgram=" .. tostring(memory.cgram) .. "\n" ..
      "cpu_state_fields=" .. tostring((function() local n=0 for _ in pairs(cpu) do n=n+1 end return n end)()) .. "\n" ..
      "wram_write_events=" .. tostring(wramWriteEvents) .. "\n" ..
      "last_wram_write_address=" .. string.format("%06X", lastWramWriteAddress) .. "\n" ..
      "last_wram_write_value=" .. string.format("%02X", lastWramWriteValue) .. "\n" ..
      "exec_events=" .. tostring(execEvents) .. "\n" ..
      "watched_exec=" .. table.concat(execLines, ",") .. "\n" ..
      "png_bytes=" .. tostring(#png) .. "\n")
    emu.log("MESENCE_PROBE_PASS: message=7000, WRAM callbacks=" .. tostring(wramWriteEvents) ..
            ", exec callbacks=" .. tostring(execEvents) .. ", screenshot=" .. tostring(#png) .. " bytes")
  end
  if endFrames >= 4 then emu.stop(screenshotSaved and 0 or 7) end
end

emu.addEventCallback(onStartFrame, emu.eventType.startFrame)
emu.addEventCallback(onEndFrame, emu.eventType.endFrame)
emu.log("MESENCE_PROBE_START: " .. romName .. " frame=" .. tostring(state.frameCount))
