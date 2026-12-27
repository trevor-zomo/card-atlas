// The subset of /api/jobs used by the scan and work progress displays.
interface JobProgress {
  step: string;
  done: number;
  total: number;
  log: readonly string[];
}

interface QueueProgress {
  waiting?: Readonly<Record<string, number>>;
  blocked?: readonly { step: string }[];
}

const STEP_DOING: Readonly<Record<string, string>> = {
  measure: "Measuring", read: "Reading", price: "Looking the prices up", grade: "AI grading",
  crop: "Cropping", check: "Checking scans", review: "Check scans before adding",
};

function cardsOf(count: number): string {
  return `${Number(count).toLocaleString()} ${Number(count) === 1 ? "card" : "cards"}`;
}

function progressOf(job: JobProgress): [number, number] | null {
  if (job.total > 0) return [job.done, job.total];
  const found = job.log.at(-1)?.match(/(\d+) of (\d+)/);
  return found ? [Number(found[1]), Number(found[2])] : null;
}

function stepLine(job: JobProgress): string {
  // A feeder reports how many cards have passed before it knows the total.
  if (job.step === "scan") return job.done ? `${cardsOf(job.done)} through the feeder so far` : "Starting the feeder …";
  const label = STEP_DOING[job.step];
  if (label) return label + (job.total > 0 ? ` ${job.done.toLocaleString()} of ${job.total.toLocaleString()}` : " …");
  return (job.log.at(-1) || "Starting …").split("\n")[0] ?? "";
}

function blockedSteps(q: QueueProgress): string[] {
  return (q.blocked || []).filter(entry => q.waiting?.[entry.step]).map(entry =>
    entry.step === "read" ? "card reader" : entry.step === "grade" ? "AI grader" : entry.step);
}
