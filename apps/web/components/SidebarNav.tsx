"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState } from "react";
import {
  Banknote,
  CalendarDays,
  ChartNoAxesCombined,
  CircleUserRound,
  ChevronDown,
  ClipboardCheck,
  Clock3,
  DatabaseBackup,
  FileClock,
  FileText,
  HandCoins,
  History,
  LayoutDashboard,
  ListChecks,
  LockKeyhole,
  ReceiptText,
  Settings,
  ShieldCheck,
  SlidersHorizontal,
  Star,
  Upload,
  Users,
  type LucideIcon,
} from "lucide-react";
import { navGroups } from "@/lib/navigation";
import type { RoleKey } from "@/lib/types";
import styles from "./SidebarNav.module.css";

const icons: Record<string, LucideIcon> = {
  "/": LayoutDashboard,
  "/me": CircleUserRound,
  "/schedule": CalendarDays,
  "/schedule/import": Upload,
  "/schedule/requests": FileClock,
  "/attendance": Clock3,
  "/attendance/review": ClipboardCheck,
  "/staff": Users,
  "/performance-reviews": Star,
  "/hr": FileText,
  "/cash-advances": HandCoins,
  "/cutoff": ClipboardCheck,
  "/payroll": Banknote,
  "/payroll/holidays": CalendarDays,
  "/payroll/benefits": HandCoins,
  "/payroll/runs": History,
  "/payslips": ReceiptText,
  "/reports/operations": ListChecks,
  "/reports": ChartNoAxesCombined,
  "/controls": SlidersHorizontal,
  "/backup": DatabaseBackup,
  "/settings": Settings,
  "/settings/security": ShieldCheck,
  "/settings/password": LockKeyhole,
};

function routeMatches(pathname: string, href: string): boolean {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(`${href}/`);
}

function activeHrefFor(pathname: string, hrefs: string[]): string | null {
  return hrefs.filter((href) => routeMatches(pathname, href)).sort((a, b) => b.length - a.length)[0] || null;
}

export function SidebarNav({ role }: { role: RoleKey }) {
  const pathname = usePathname();
  const visibleItems = navGroups.flatMap((group) => group.items).filter((item) => item.roles.includes(role));
  const activeHref = activeHrefFor(pathname, visibleItems.map((item) => item.href));
  const [overrides, setOverrides] = useState<{ pathname: string; groups: Record<number, boolean> }>({ pathname, groups: {} });

  return (
    <nav className={styles.nav} aria-label="Main navigation" data-sidebar-scroll>
      {navGroups.map((group, index) => {
        const items = group.items.filter((item) => item.roles.includes(role));
        if (!items.length) return null;
        const containsActive = items.some((item) => item.href === activeHref);
        const defaultOpen = containsActive || (pathname === "/" && group.label === "Operations");
        const open = !group.label || (overrides.pathname === pathname ? overrides.groups[index] ?? defaultOpen : defaultOpen);
        const listId = `sidebar-group-${index}`;
        return (
          <section className={styles.section} key={`${group.label || "primary"}-${index}`}>
            {group.label ? <>
              <button
                className={styles.groupToggle}
                type="button"
                aria-expanded={open}
                aria-controls={listId}
                onClick={() => setOverrides((old) => ({
                  pathname,
                  groups: { ...(old.pathname === pathname ? old.groups : {}), [index]: !open },
                }))}
              >
                <span>{group.label}</span>
                <ChevronDown aria-hidden="true" size={14} className={open ? styles.chevronOpen : undefined} />
              </button>
              <div className={styles.railDivider} aria-hidden="true" />
            </> : null}
            <div id={listId} className={`${styles.list} ${!open ? styles.listHidden : ""}`}>
              {items.map((item) => {
                const Icon = icons[item.href] || FileText;
                const active = item.href === activeHref;
                return (
                  <Link
                    aria-current={active ? "page" : undefined}
                    aria-label={item.label}
                    className={`${styles.link} ${active ? styles.active : ""}`}
                    href={item.href}
                    key={item.href}
                    onClick={() => document.documentElement.removeAttribute("data-sidebar-mobile-open")}
                    title={item.label}
                  >
                    <span className={styles.icon} aria-hidden="true"><Icon size={17} strokeWidth={1.9} /></span>
                    <span>{item.label}</span>
                  </Link>
                );
              })}
            </div>
          </section>
        );
      })}
    </nav>
  );
}
