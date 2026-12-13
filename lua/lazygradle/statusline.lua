local M = {}

--- state = { phase = "idle"|"running"|"done", task, status, errors }
function M.text(state)
  if state.phase == "running" then
    return "gradle: running " .. (state.task or "")
  end
  if state.phase == "done" then
    if state.status == "success" then
      return "gradle: ok"
    elseif state.status == "cancelled" then
      return "gradle: cancelled"
    elseif (state.errors or 0) > 0 then
      return ("gradle: %d failed"):format(state.errors)
    end
    return "gradle: failed"
  end
  return "gradle: idle"
end

return M
