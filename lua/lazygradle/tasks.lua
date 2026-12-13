-- Task list cache (per root) and picker item building.
local cli = require("lazygradle.cli")

local M = {}
local cache = {} -- root -> { names = {...}, items = {{name, description}} }
local waiters = {} -- root -> callbacks waiting for a load in progress

--- Pure: names matching `lead` (prefix).
function M.filter(names, lead)
  local out = {}
  for _, n in ipairs(names) do
    if lead == "" or vim.startswith(n, lead) then
      out[#out + 1] = n
    end
  end
  return out
end

function M.cached(root)
  return cache[root]
end

local function flush(root, value)
  local cbs = waiters[root] or {}
  waiters[root] = nil
  for _, f in ipairs(cbs) do
    f(value)
  end
end

--- Load (once) the task list of `root`. `cb(entry)` gets the cache entry, or nil when the
--- load failed (the error was already reported). Callers during a load are queued.
function M.load(root, cb)
  if cache[root] then
    return cb and cb(cache[root])
  end
  local loading = waiters[root] ~= nil
  waiters[root] = waiters[root] or {}
  if cb then
    table.insert(waiters[root], cb)
  end
  if loading then
    return
  end
  cli.query(root, { "tasks" }, function(doc)
    local names = {}
    for _, t in ipairs(doc.tasks or {}) do
      names[#names + 1] = t.name
    end
    cache[root] = { names = names, items = doc.tasks or {} }
    flush(root, cache[root])
  end, function()
    flush(root, nil)
  end)
end

function M.invalidate(root)
  if root then
    cache[root] = nil
  else
    cache = {}
  end
end

--- Pure: build picker entries. saved = list from `saved`, runs = list from `history`,
--- tasks = list from `tasks`. Saved first, then recent tasks, then the rest.
function M.build_items(saved, runs, tasks)
  local items, seen = {}, {}
  for _, s in ipairs(saved or {}) do
    items[#items + 1] = {
      kind = "saved",
      task = s.task_name,
      saved = s.id,
      label = ("[saved] %s  (%s)"):format(s.label or s.task_name, s.task_name),
    }
  end
  for _, r in ipairs(runs or {}) do
    if r.task and not seen[r.task] then
      seen[r.task] = true
      items[#items + 1] = { kind = "recent", task = r.task, label = "[recent] " .. r.task }
    end
  end
  for _, t in ipairs(tasks or {}) do
    local desc = (t.description and t.description ~= vim.NIL and t.description ~= "") and ("  " .. t.description) or ""
    items[#items + 1] = { kind = "task", task = t.name, label = t.name .. desc }
  end
  return items
end

return M
