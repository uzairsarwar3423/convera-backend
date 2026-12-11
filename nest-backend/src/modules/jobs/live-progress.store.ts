const LIVE_JOB_PROGRESS = new Map<string, number>();

export function setLiveJobProgress(jobId: string, progress: number): void {
  if (LIVE_JOB_PROGRESS.size >= 5000) {
    const oldestKey = LIVE_JOB_PROGRESS.keys().next().value;
    if (oldestKey) LIVE_JOB_PROGRESS.delete(oldestKey);
  }
  LIVE_JOB_PROGRESS.set(jobId, Math.max(1, Math.min(99, Math.round(progress))));
}

export function getLiveJobProgress(jobId: string): number | undefined {
  return LIVE_JOB_PROGRESS.get(jobId);
}

export function clearLiveJobProgress(jobId: string): void {
  LIVE_JOB_PROGRESS.delete(jobId);
}
