-- MesenCE 2.2.1 headless CI probe. Synthetic ROM only; no user ROM is included.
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

local size = emu.getScreenSize()
local state = emu.getState()
local cpu = emu.getCpuState(emu.cpuType.snes)
local memory = {
  wram = emu.getMemorySize(emu.memType.snesWorkRam),
  vram = emu.getMemorySize(emu.memType.snesVideoRam),
  cgram = emu.getMemorySize(emu.memType.snesCgRam)
}

local wramWriteEvents = 0
local lastWramWriteAddress = -1
local lastWramWriteValue = -1
local execEvents = 0
local lastExecAddress = -1

-- The synthetic SNES program writes $42 to $18B3 and $17 to $18B5.
-- snesWorkRam callbacks should report WRAM-relative addresses.
emu.addMemoryCallback(function(address, value)
  wramWriteEvents = wramWriteEvents + 1
  lastWramWriteAddress = address
  lastWramWriteValue = value
end, emu.callbackType.write, 0x18B3, 0x18B5,
   emu.cpuType.snes, emu.memType.snesWorkRam)

-- The reset stub starts executing at absolute S-CPU address $00:8000.
emu.addMemoryCallback(function(address, opcode)
  execEvents = execEvents + 1
  lastExecAddress = address
end, emu.callbackType.exec, 0x008000, 0x008000,
   emu.cpuType.snes, emu.memType.snesMemory)

local endFrames = 0
local screenshotSaved = false

local function onEndFrame()
  endFrames = endFrames + 1
  if not screenshotSaved and endFrames >= 2 then
    if wramWriteEvents < 2 then
      writeText("probe-result.txt",
        "FAIL: expected two WRAM callbacks, got " .. tostring(wramWriteEvents) .. "\n" ..
        "last_wram_address=" .. tostring(lastWramWriteAddress) .. "\n" ..
        "last_wram_value=" .. tostring(lastWramWriteValue) .. "\n")
      emu.stop(8)
      return
    end
    if execEvents < 1 or lastExecAddress ~= 0x008000 then
      writeText("probe-result.txt",
        "FAIL: expected CPU exec callback at $008000, got " .. tostring(lastExecAddress) .. "\n" ..
        "exec_events=" .. tostring(execEvents) .. "\n")
      emu.stop(9)
      return
    end

    local png = emu.takeScreenshot()
    if type(png) ~= "string" or #png < 32 then
      writeText("probe-result.txt", "FAIL: takeScreenshot returned no PNG bytes\n")
      emu.stop(4)
      return
    end
    if string.sub(png, 1, 8) ~= "\137PNG\r\n\26\n" then
      writeText("probe-result.txt", "FAIL: screenshot data does not have a PNG signature\n")
      emu.stop(5)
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
    writeText("probe-result.txt",
      "PASS\n" ..
      "rom=" .. romName .. "\n" ..
      "sha1=" .. tostring(info.fileSha1Hash or "") .. "\n" ..
      "screen=" .. tostring(size.width) .. "x" .. tostring(size.height) .. "\n" ..
      "frames=" .. tostring(endFrames) .. "\n" ..
      "wram=" .. tostring(memory.wram) .. "\n" ..
      "vram=" .. tostring(memory.vram) .. "\n" ..
      "cgram=" .. tostring(memory.cgram) .. "\n" ..
      "cpu_state_fields=" .. tostring((function() local n=0 for _ in pairs(cpu) do n=n+1 end return n end)()) .. "\n" ..
      "wram_write_events=" .. tostring(wramWriteEvents) .. "\n" ..
      "last_wram_write_address=" .. string.format("%06X", lastWramWriteAddress) .. "\n" ..
      "last_wram_write_value=" .. string.format("%02X", lastWramWriteValue) .. "\n" ..
      "exec_events=" .. tostring(execEvents) .. "\n" ..
      "last_exec_address=" .. string.format("%06X", lastExecAddress) .. "\n" ..
      "png_bytes=" .. tostring(#png) .. "\n")
    emu.log("MESENCE_PROBE_PASS: " .. tostring(size.width) .. "x" .. tostring(size.height) ..
            ", WRAM callbacks=" .. tostring(wramWriteEvents) ..
            ", exec callbacks=" .. tostring(execEvents) ..
            ", screenshot=" .. tostring(#png) .. " bytes")
  end
  if endFrames >= 4 then
    emu.stop(screenshotSaved and 0 or 7)
  end
end

emu.addEventCallback(onEndFrame, emu.eventType.endFrame)
emu.log("MESENCE_PROBE_START: " .. romName .. " frame=" .. tostring(state.frameCount))
