import { mondayOfWeek, todayInManilaIso } from "./period";

export function scheduleDayForWeek(days: string[], requestedDay?: string | null, initialDay?: string) {
  if (requestedDay && days.includes(requestedDay)) return requestedDay;
  if (initialDay && days.includes(initialDay)) return initialDay;
  const today = todayInManilaIso();
  return days.includes(today) ? today : days[0];
}

export function scheduleDayHref(search: string, day: string) {
  const params = new URLSearchParams(search);
  params.set("week_start", mondayOfWeek(day));
  params.set("day", day);
  return `/schedule?${params.toString()}#schedule-grid`;
}

export function preserveScheduleDay(href: string, search: string) {
  const [pathname, query = ""] = href.split("?");
  const params = new URLSearchParams(query);
  const day = new URLSearchParams(search).get("day");
  if (day && /^\d{4}-\d{2}-\d{2}$/.test(day) && mondayOfWeek(day) === params.get("week_start")) {
    params.set("day", day);
  }
  return `${pathname}?${params.toString()}`;
}
