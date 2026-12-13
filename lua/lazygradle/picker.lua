local cli = require("lazygradle.cli")
local tasks = require("lazygradle.tasks")
local runner = require("lazygradle.runner")
local notify = require("lazygradle.notify")

local M = {}

function M.open(root)
  if not root then
    return notify.error("no Gradle project found for this buffer")
  end
  local data, left = {}, 3
  local function done(key, val)
    data[key] = val
    left = left - 1
    if left > 0 then
      return
    end
    local items = tasks.build_items(data.saved, data.runs, data.tasks)
    if #items == 0 then
      return notify.warn("no tasks found")
    end
    vim.ui.select(items, {
      prompt = "Gradle task",
      format_item = function(it)
        return it.label
      end,
    }, function(choice)
      if not choice then
        return
      end
      local flags = choice.saved and { "--saved", choice.saved } or {}
      runner.execute(root, runner.run_spec(choice.task, {}, flags), choice.task)
    end)
  end
  -- A failed query counts as done (with no items) so the picker still opens.
  cli.query(root, { "saved" }, function(d)
    done("saved", d.saved)
  end, function()
    done("saved", nil)
  end)
  cli.query(root, { "history", "--limit", "10" }, function(d)
    done("runs", d.runs)
  end, function()
    done("runs", nil)
  end)
  tasks.load(root, function(c)
    done("tasks", c and c.items)
  end)
end

return M
