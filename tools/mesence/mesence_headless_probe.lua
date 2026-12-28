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

local endFrames = 0
local screenshotSaved = false

local function onEndFrame()
  endFrames = endFrames + 1
  if not screenshotSaved and endFrames >= 2 then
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
      "png_bytes=" .. tostring(#png) .. "\n")
    emu.log("MESENCE_PROBE_PASS: " .. tostring(size.width) .. "x" .. tostring(size.height) ..
            ", screenshot=" .. tostring(#png) .. " bytes")
  end
  if endFrames >= 4 then
    emu.stop(screenshotSaved and 0 or 7)
  end
end

emu.addEventCallback(onEndFrame, emu.eventType.endFrame)
emu.log("MESENCE_PROBE_START: " .. romName .. " frame=" .. tostring(state.frameCount))
