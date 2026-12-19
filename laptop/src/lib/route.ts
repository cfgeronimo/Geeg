import { useCallback, useEffect, useState } from "react";

/** The pages of the app. Each has its own address after the "#", so a reload stays on it. */
export type Route = "tasks" | "approvals" | "devices" | "pair" | "tools" | "audit" | "tester" | "settings";

export const PATHS: Record<Route, string> = {
  tasks: "#/tasks",
  approvals: "#/approvals",
  devices: "#/devices",
  pair: "#/devices/pair",
  tools: "#/tools",
  audit: "#/audit",
  tester: "#/tester",
  settings: "#/settings",
};

function read(): Route {
  const hash = window.location.hash;
  const found = (Object.keys(PATHS) as Route[]).find((route) => PATHS[route] === hash);
  return found ?? "tasks";
}

/** The page that is shown, and a way to go to another. Back and forward work as in a browser. */
export function useRoute(): [Route, (to: Route) => void] {
  const [route, setRoute] = useState<Route>(read);
  useEffect(() => {
    const onChange = () => setRoute(read());
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  const go = useCallback((to: Route) => {
    window.location.hash = PATHS[to];
    setRoute(to);
  }, []);
  return [route, go];
}
