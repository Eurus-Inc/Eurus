// Shutting down without dropping requests (review item M1, decision D-1h).
//
// When the platform (Docker, Kubernetes) wants the app to stop, it sends SIGTERM and, some seconds later, SIGKILL.
// A good shutdown in that window goes in this order:
//   1. Say "not ready" at once, so the load balancer stops sending NEW requests here (readiness answers 503).
//   2. Let requests that are already running finish (Nest closes the web server, which waits for them).
//   3. Close the database pool LAST (Db.onApplicationShutdown), because those requests still need it.
//   4. If all of that takes longer than the grace period, exit anyway, before the platform's hard kill.
//
// Nest's own order is: onModuleDestroy -> beforeApplicationShutdown -> close the web server -> onApplicationShutdown.
// Draining starts in onModuleDestroy, the earliest hook, so step 1 happens before anything else.

import { Injectable, OnModuleDestroy } from '@nestjs/common';

@Injectable()
export class Lifecycle implements OnModuleDestroy {
  private drainingSince: number | null = null;

  /** True from the moment shutdown starts. Readiness reports 503 while this is true. */
  get draining(): boolean {
    return this.drainingSince !== null;
  }

  /** Marks the app as shutting down. Safe to call more than once. */
  startDraining(): void {
    this.drainingSince ??= Date.now();
  }

  onModuleDestroy(): void {
    this.startDraining();
  }
}

/**
 * Makes sure the process exits within `graceMs` after the first SIGTERM or SIGINT, even if a request or a
 * shutdown hook hangs. The timer is `unref`'d, so it never keeps an otherwise finished process alive.
 * Returns a function that removes the listeners again (used by tests).
 */
export function armShutdownDeadline(graceMs: number, exit: (code: number) => void = process.exit): () => void {
  const onSignal = (signal: NodeJS.Signals) => {
    const timer = setTimeout(() => {
      console.error(`shutdown did not finish within ${graceMs} ms after ${signal}; exiting`);
      exit(1);
    }, graceMs);
    timer.unref();
  };
  process.once('SIGTERM', onSignal);
  process.once('SIGINT', onSignal);
  return () => {
    process.off('SIGTERM', onSignal);
    process.off('SIGINT', onSignal);
  };
}
