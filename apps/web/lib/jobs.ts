// SPDX-License-Identifier: AGPL-3.0-or-later
// Live job progress: Server-Sent Events from /api/jobs/{id}/events, with polling as the fallback.

import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import { isActiveJob, type Job } from "./types";

const POLL_MS = 3000;

/**
 * Follow a job until it finishes. Returns the latest job snapshot (null until the first one arrives) and calls
 * `onFinished` once, with the final job, or with null when the job no longer exists.
 *
 * The server ends the event stream when the job finishes; EventSource would then reconnect on its own, so the
 * stream is closed here as soon as a terminal status arrives.
 */
export function useJobStream(jobId: string | null, onFinished?: (job: Job | null) => void): Job | null {
  const [job, setJob] = useState<Job | null>(null);
  const cb = useRef(onFinished);
  useEffect(() => {
    cb.current = onFinished;
  }, [onFinished]);

  useEffect(() => {
    setJob(null);
    if (!jobId) return;
    let stopped = false;
    let es: EventSource | null = null;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const stop = () => {
      stopped = true;
      es?.close();
      es = null;
      if (timer) clearTimeout(timer);
      timer = null;
    };
    const finish = (j: Job | null) => {
      if (stopped) return;
      stop();
      cb.current?.(j);
    };
    const handle = (j: Job) => {
      if (stopped) return;
      setJob(j);
      if (!isActiveJob(j.status)) finish(j);
    };
    const poll = async () => {
      if (stopped) return;
      try {
        handle(await api<Job>(`/jobs/${jobId}`));
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) {
          finish(null);
          return;
        }
        /* transient: try again */
      }
      if (!stopped) timer = setTimeout(poll, POLL_MS);
    };

    if (typeof EventSource === "undefined") {
      poll();
      return stop;
    }
    let errors = 0;
    const source = new EventSource(`/api/jobs/${jobId}/events`);
    es = source;
    source.onmessage = (e: MessageEvent<string>) => {
      errors = 0;
      try {
        handle(JSON.parse(e.data) as Job);
      } catch {
        /* ignore malformed frames */
      }
    };
    source.onerror = () => {
      if (stopped) return;
      errors += 1;
      if (source.readyState === EventSource.CLOSED || errors >= 3) {
        source.close();
        es = null;
        poll();
      }
    };
    return stop;
  }, [jobId]);

  return job;
}
