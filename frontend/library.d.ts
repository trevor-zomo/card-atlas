// Loaded /api/state and related read models. CSV fields are strings, including numeric grades and prices.
interface FrozenCards {library_key: string; card_ids: string[]; _versions: Record<string, string | undefined>}
interface Printing { year: string; brand: string; card_number: string; player: string }
interface SharedScan {
  card_id: string;
  shared_faces?: string; page_dispute?: boolean;
  shared_image?: boolean;
  shared_retake?: ScanFace;
}
interface StoredLocation {
  box: string; row: string; divider: string; binder: string; page: string; slot: string;
  custom: boolean; container: string; title: string;
}
interface CardView extends InspectionCard, SharedScan, Printing {
  batch: string; position: string; image_revision: string; edit_version: string;
  card_code: string; team: string; player_position?: string; scanned_at: string; sides: string;
  load_id: string; load_place: number; load_size: number; location: StoredLocation;
  status: string; duplicate: string; same_as: string; triage: string; kept_apart: string;
  rarity: string; category: string; note: string; capture_source: string; card_size: string;
  read_by: string; read_source?: string; identify_note: string; unread: boolean; needs_look: boolean; alert: string;
  worth: string; price_ungraded: string; grading_gain: string; long_gain: string;
  price_product: string; price_note: string; price_dearest: string; price_unconfirmed: boolean;
  scan_grade: string; own_grade: string; condition_grade: string; ai_grade: string; ai_expected: string;
  ai_probs: string; condition_note: string; corners_seen: string; back_corners_seen: string;
  worth_grading: boolean; long_shot: boolean; closer_look: string; set_aside: string;
  judged_grade: string; judged_price: string; grading_note: string; submission_eligible: boolean;
  device_review_version?: string; second_look: string;
  copy_count: number; copy_number: number; position_conflict?: boolean; position_review?: PositionPlan;
  rescan_target?: string; rescan_blocked?: string; same_files_as?: string; corner_wear?: string;
  value: string; centring_grade: string; grading_status: string; feeder_hold?: string;
  [price: `price_psa${number}`]: string;
  ai_prob_map: Record<string, number>;
  ladder?: {grade: string; mark: string; price: string}[];
  long_grade: string; ai_model: string; ai_ev: {expected_net: number; p_covered: number; fully_quoted?: boolean} | null;
  centering_worst: string; centering_left_right: string; centering_top_bottom: string; receipt_order?: number;
  review_summary?: ReviewSummary;
  border_marks?: string; front_original?: string; back_original?: string;
  measurement_hold?: string; repeated_margin_review?: string; backing_clearance_review?: string;
  submission_evidence_review?: string; feed_cut_before_edit?: string;
}
interface ActivityEntry {
  seq: number; id: string; created: string; kind: string; title: string; card_id: string;
  player: string; count: number; run_id: string; can_undo: boolean; status: string;
}
interface ActivityPage { items: ActivityEntry[]; more: boolean }
interface FieldChange { before: string; after: string; field: string; label: string }
interface ChangeDetail extends ActivityEntry { cards: {card_id: string; changes: FieldChange[]}[] }
interface SubmissionRecord extends Printing {
  card_id: string; id: string; status: "submitted" | "returned" | "voided"; submitted: string;
  reference: string; ai_grade: string; grade: string; difference: string; certificate: string;
  evidence: string; verified_date: string;
}
interface GradingHistory {
  card_id: string; version: string; capture_id: string; specimen_id: string; original_card_id: string;
  blocked: string; today: string; records: SubmissionRecord[]; captures: {card_id: string; capture_id: string}[];
}
interface IdentityItem extends SharedScan {
  status: string; version: string; check_pair?: boolean; pair_hint?: string; warning?: string;
  read?: boolean; can_read?: boolean; can_read_local?: boolean;
}
interface InboxEntry extends SharedScan {
  kind: string; reason: string; target_id: string; later: boolean; version: string;
}
interface ReviewInbox {
  items: InboxEntry[]; identified: number; opportunities: string[];
  resume: string; resume_version: string; resume_group: string; resume_card: string;
}
interface IntakeLoad {
  coverage?: {incomplete: string[]; inspect: string[]; rescan: string[]; backing: Record<string, number>;
    copies: string[]; unverified: string[]; unknown: string[]};
  artifact_reviews?: Record<string, Partial<Record<ScanFace, boolean>>>;
  id: string; batch: string; scanned_at: string; first_card_id: string; card_ids: string[];
  captured: number; added: number; removed: number; linked: number; matches: number; identified: number;
  measured: number; graded: number; priced: number; value: string; aside: number; waiting: Record<string, number>;
}
interface CaptureIssue { code?: string; side: string; title: string; advice: string; card_id?: string }
interface CaptureItem { index: number; issues: CaptureIssue[] }
interface CaptureReview {
  token: string; total: number; items: CaptureItem[]; second_look?: boolean; rescan_target?: string;
}
interface RepairScan extends SharedScan {
  place?: number; total?: number; protected?: boolean; manual?: boolean;
  front_file?: string; back_file?: string; front_rotation?: number; back_rotation?: number;
  front_name?: string; back_name?: string; image_revision?: string; version?: string;
}
interface CleanupStep {
  card_id: string; kind: "pair" | "identity" | "rescan"; scan?: RepairScan; clue?: Printing; reason: string;
}
interface CleanupPass {
  active: boolean; total: number; remaining: number; skipped: number; added: number; version: string;
  counts: {pair: number; identity: number; rescan: number}; current: CleanupStep | null;
}
interface StorageContainer { id: string; name: string; kind: "box" | "binder"; card_ids: string[] }
interface StoragePull {
  card_id: string; version: string; kinds: ("review" | "aside" | "rescan" | "submit" | "personal")[];
  state: "waiting" | "pulled" | "returned";
}
interface CopyGroup {card_ids: string[]; measured: number; leaders: string[]; limit: number | null}
interface StorageSnapshot {containers: StorageContainer[]; pulls: StoragePull[]; copies: CopyGroup[]}
interface StorageOptions {
  returning?: boolean;
  offset?: number; ids?: string[]; cid?: string; scope?: string; query?: string; container?: string; kind?: string; status?: string;
}
interface LibraryTotals { cards: number; value: string | number }
interface LibraryHome {
  source: {key: string; host: string; label: string; name: string};
  storage: StorageSnapshot;
  cleanup: CleanupPass; inbox: ReviewInbox; loads: IntakeLoad[];
  quick_review: {count: number; reviewed: number; load_id: string; version: string};
  grading_center: {count: number};
}
interface ScannerDevice {device: string; preferred: boolean; label?: string}
type JobLane = "scan" | "work";
interface WorkerJob extends JobProgress {
  lane: JobLane; state: string; kind: string; name: string; started_at: string;
  number: number; request_id?: string; message: string; problem: string; cancellable: boolean;
  load_id?: string; run_id?: string; card_ids?: string[]; quality_review?: CaptureReview;
  library_key?: string; already_added?: false; upload_id?: string; automatic?: boolean; saved_scan?: string;
}
interface QueueStatus extends QueueProgress {
  cards: number; state: string; waiting: Readonly<Record<string, number>>; retry_in?: number | null;
}
interface JobLanes {scan: WorkerJob | null; work: WorkerJob | null}
interface JobReport extends JobLanes {queue?: QueueStatus; revision: string; feeder_revision: string}
interface ServiceStatus {best_val_mae?: number; reachable: boolean | null; url: string; model: string; checked_at: string; detail: string}
interface AtlasState {
  library: string; cards: CardView[]; sets: CollectionSet[]; home: LibraryHome;
  scanner: boolean; can_notify: boolean; mac_reader_only: boolean; reader: ServiceStatus; grader: ServiceStatus;
  activity: {cursor: number; added: number; edits: number; items: ActivityEntry[]};
  rescan_session: GuidedSession | null; rescan_center: RescanItem[]; guided_rescans: boolean;
  failed_scans: SavedScan[]; scan_repairs: {card_id: string; kind: string; reason: string}[];
  queue: QueueStatus; jobs: JobReport;
  stale_measurements: number; stale_by_batch: Record<string, number>;
  defaults: {resolution: number; url: string; model: string; grader_url: string; grader_model: string};
  settings: {fee: number; min_gain: number; keep_value: number; auto: boolean; notify: boolean;
    reader_url: string; reader_model: string; grader_url: string};
  identity_queue: {mac_reader_only?: boolean; local_reader?: boolean; external_reader?: boolean; confirmed: number; items: IdentityItem[]};
  set_aside_scans: (SavedScan & {id: string; revision: string})[];
  price_db: {guide_rows: number; checklist_rows: number; sets: number; psa8_rows: number; last_import: string; has_token: boolean};
  submission: {cards: number; fees: string; raw_value: string; graded_value: string; net: string};
}
interface SavedScan {
  batch?: string; dpi?: number; rescan_target?: string;
  pages: number; incomplete: number; unassigned: number; missing: number; revision?: string; review_required?: boolean;
  name: string; review_load_id: string; protected?: boolean }
interface PilotEvidence {
  name: string; load_id: string; expected_positions: number; review_only: boolean; protected?: boolean;
  issue?: string; recovery_issue?: string; version?: number; library_key?: string; source_revision?: string;
  unassigned?: number;
}
interface SavedPage {
  page: number; status: string; files: string[]; channel?: ScanFace; reason?: string;
}
interface PositionReport extends PilotEvidence {
  verified_prefix: number; unassigned: number; verified_positions: number[];
  positions: {position: number; pages: [SavedPage, SavedPage]}[];
}
type PilotComparison = PilotEvidence & (
  | {published: true; complete_positions: number; card_ids: string[]; positions?: never}
  | {published: false; complete_positions?: never; card_ids?: never; source_revision: string;
    positions: {position: number; status: string; pages: {page: number; preview: string}[]}[]}
);
interface SavedInspection {
  item: SavedScan; key: string; stamp: string; report?: PositionReport;
  pending: false | "inspect" | "compare" | "recover"; dialog?: HTMLDialogElement | null; error?: string;
}
type PositionCheck = SavedInspection & {report: PositionReport};
interface PositionPlan {members: string[]; counted: string[]; unassigned: string[]}
interface RescanItem {
  kind: "match" | "capture"; card_id: string; priority: number; pulled: boolean; requested: boolean;
  locations: string[]; target_id: string; candidates: string[]; reason: string; facts?: string[];
  local_read_version?: string; can_read?: boolean; read?: boolean;
}
interface MeasurementCounts {
  old?: number | null; new?: number | null; old_front?: string; old_back?: string; front?: string; back?: string;
}
interface GuidedStep extends MeasurementCounts {
  card_id: string; message: string; phase: string; feeder_allowed?: boolean; scan_id?: string;
  reason: string; locations: string[]; missing?: string[]; ok?: boolean; backed?: number; jpeg_review?: string[];
}
interface GuidedSession {
  version: string; step: string; current?: GuidedStep; total: number; done: number;
  retries: number; accepted: number; skipped: number; aside: number;
  outcomes: (MeasurementCounts & {action: string; card_id: string; scan_id?: string})[];
}
type MeasurementStatus = "pending" | "saved" | "protected" | "dismissed" | "undone";
interface MeasurementChange extends MeasurementCounts {
  state: MeasurementStatus; card_id: string; batch: string; player: string; reason: string;
  previous_reason: string; previous_level: string; level: string; keep_only?: boolean; remeasure?: boolean;
}
interface MeasurementSummary extends Record<MeasurementStatus, number> {
  id: string; created: string; label: string; total: number; unchanged: number;
}
interface MeasurementRun extends MeasurementSummary {changes: MeasurementChange[]}
