-- Run only for an explicitly authorised update of ElevenReader Recorder.
-- Uses native Accessibility controls; never changes browser permissions,
-- never reloads Reader, never deletes an extension or restarts the app.
on labelOf(el)
 tell application "System Events"
  set resultText to ""
  try
   set resultText to name of el as text
  end try
  try
   set resultText to resultText & " " & description of el as text
  end try
  return resultText
 end tell
end labelOf

on findControl(root, labels, depthLeft)
 if depthLeft < 0 then return missing value
 tell application "System Events"
  try
   set elementRole to role of root
   set txt to my labelOf(root)
   if elementRole is in {"AXButton", "AXRadioButton", "AXCheckBox", "AXMenuItem"} then
    repeat with wanted in labels
     if txt contains (wanted as text) then return root
    end repeat
   end if
   set children to UI elements of root
   repeat with child in children
    set found to my findControl(child, labels, depthLeft - 1)
    if found is not missing value then return found
   end repeat
  end try
 end tell
 return missing value
end findControl

on findRecorder(root, depthLeft)
 if depthLeft < 0 then return missing value
 tell application "System Events"
  try
   if my labelOf(root) contains "ElevenReader Recorder" then return root
   repeat with child in UI elements of root
    set found to my findRecorder(child, depthLeft - 1)
    if found is not missing value then return found
   end repeat
  end try
 end tell
 return missing value
end findRecorder

on pressControl(el)
 tell application "System Events"
  if enabled of el is false then error "Штатная кнопка недоступна; действие не выполнено."
  perform action "AXPress" of el
 end tell
end pressControl

on countControls(root, labels, depthLeft)
 if depthLeft < 0 then return 0
 set total to 0
 tell application "System Events"
  try
   if role of root is "AXButton" then
    set txt to my labelOf(root)
    repeat with wanted in labels
     if txt contains (wanted as text) then
      set total to 1
      exit repeat
     end if
    end repeat
   end if
   repeat with child in UI elements of root
    set total to total + my countControls(child, labels, depthLeft - 1)
   end repeat
  end try
 end tell
 return total
end countControls

tell application "System Events"
 set targetProcess to missing value
 repeat with appProcess in application processes
  if name of appProcess is in {"Codex", "ChatGPT"} then
   if (count of windows of appProcess) > 0 then
    set targetProcess to appProcess
    exit repeat
   end if
  end if
 end repeat
 if targetProcess is missing value then error "Окно Codex/ChatGPT не предоставлено Accessibility. Автоматическое обновление не выполнено; файлы подготовлены."
end tell

-- Resolve fresh controls at every step, rather than retaining screen coordinates.
set recorder to my findRecorder(targetProcess, 18)
if recorder is missing value then
 tell application "System Events"
  try
   set appMenu to menu 1 of menu bar item 2 of menu bar 1 of targetProcess
   set settingsItem to my findControl(appMenu, {"Настройки", "Settings"}, 3)
   if settingsItem is not missing value then my pressControl(settingsItem)
  end try
 end tell
 delay 0.5
 set browserButton to my findControl(targetProcess, {"Браузер", "Browser"}, 18)
 if browserButton is not missing value then my pressControl(browserButton)
 delay 0.5
 set extensionsButton to my findControl(targetProcess, {"Расширения", "Extensions"}, 18)
 if extensionsButton is not missing value then my pressControl(extensionsButton)
 delay 0.5
 set recorder to my findRecorder(targetProcess, 18)
end if
if recorder is missing value then error "Карточка ElevenReader Recorder не найдена. Ничего не перезапущено."

set container to recorder
repeat 5 times
 tell application "System Events"
  try
   set container to value of attribute "AXParent" of container
  on error
   exit repeat
  end try
 end tell
 set reloadLabels to {"Перезапустить", "Перезагрузить", "Обновить", "Reload", "Restart"}
 set reloadButton to my findControl(container, reloadLabels, 4)
 if reloadButton is not missing value and my countControls(container, reloadLabels, 4) is 1 then
  my pressControl(reloadButton)
  return "Нажата штатная кнопка обновления ElevenReader Recorder. Вкладки Reader не обновлялись. Версию следует подтвердить на новой пустой вкладке."
 end if
end repeat
error "Кнопка обновления в карточке Recorder не найдена. Ничего не перезапущено."
