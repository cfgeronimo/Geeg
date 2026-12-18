import { useCallback, useEffect, useMemo, useState } from "react";
import type { Api } from "../api";
import { type AppStatus, type TaskView, messageOf } from "../types";

export type Phase = "loading" | "ready" | "error";

/**
 * The tasks as the core has them. It reads them once, then follows the session log from the
 * number the core gave, and reads a task again whenever the log names it.
 */
export function useTasks(api: Api) {
  const [phase, setPhase] = useState<Phase>("loading");
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<AppStatus | null>(null);
  const [byId, setById] = useState<ReadonlyMap<string, TaskView>>(new Map());
  const [round, setRound] = useState(0);

  // Answers can arrive out of order. One that is older than what is shown is dropped.
  const upsert = useCallback((task: TaskView) => {
    setById((before) => {
      const shown = before.get(task.id);
      if (shown && shown.updated_at > task.updated_at) return before;
      return new Map(before).set(task.id, task);
    });
  }, []);

  useEffect(() => {
    let gone = false;
    let stop: (() => void) | null = null;
    setPhase("loading");
    setError(null);
    void (async () => {
      try {
        const now = await api.status();
        if (gone) return;
        setStatus(now);
        if (!now.ready) {
          setError(now.message ?? "The core did not start, and gave no reason.");
          setPhase("error");
          return;
        }
        const list = await api.listTasks();
        if (gone) return;
        setById(new Map(list.map((task) => [task.id, task])));
        setPhase("ready");
        const stopFollowing = await api.follow(now.last_seq, (entry) => {
          if (gone || !entry.task_id) return;
          api.getTask(entry.task_id).then(
            (task) => {
              if (!gone) upsert(task);
            },
            () => {
              // The task is gone or the core stopped. The next reload shows which.
            },
          );
        });
        if (gone) stopFollowing();
        else stop = stopFollowing;
      } catch (failure) {
        if (gone) return;
        setError(messageOf(failure));
        setPhase("error");
      }
    })();
    return () => {
      gone = true;
      stop?.();
    };
  }, [api, round, upsert]);

  const tasks = useMemo(() => [...byId.values()], [byId]);
  const reload = useCallback(() => setRound((n) => n + 1), []);
  return { phase, error, status, tasks, upsert, reload };
}
