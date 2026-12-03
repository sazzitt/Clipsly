import React, { useCallback, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  AlertCircle,
  CalendarClock,
  CheckCircle2,
  ClipboardCopy,
  Download,
  ExternalLink,
  Instagram,
  RefreshCw,
  RotateCcw,
  Send,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  UploadCloud,
  XCircle,
  Youtube,
} from "lucide-react";
import { PageContainer } from "../../components/layout/PageContainer";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../components/ui/card";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Progress } from "../../components/ui/progress";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../../components/ui/tabs";
import { api, ClipslyApiError } from "../../services/api";
import type {
  Clip,
  ManualPublishPackage,
  PublishJob,
  PublishPlatformTarget,
} from "../../types/api";
import { RightsReviewPanel } from "./components/RightsReviewPanel";

interface TargetDraftState {
  title: string;
  caption: string;
  description: string;
  tagsText: string;
  hashtagsText: string;
  categoryId: string;
  privacyStatus: string;
  madeForKids: boolean;
}

const YOUTUBE_CATEGORIES = [
  { id: "22", label: "22 — People & Blogs" },
  { id: "27", label: "27 — Education" },
  { id: "28", label: "28 — Science & Technology" },
  { id: "24", label: "24 — Entertainment" },
  { id: "20", label: "20 — Gaming" },
  { id: "10", label: "10 — Music" },
];

function statusBadgeClass(status: string): string {
  switch (status) {
    case "PUBLISHED":
      return "bg-emerald-500/15 text-emerald-300 border-emerald-500/40";
    case "UPLOADING":
    case "READY":
      return "bg-blue-500/15 text-blue-300 border-blue-500/40";
    case "SCHEDULED":
      return "bg-violet-500/15 text-violet-300 border-violet-500/40";
    case "REVIEW_REQUIRED":
      return "bg-amber-500/15 text-amber-300 border-amber-500/40";
    case "FAILED":
      return "bg-red-500/15 text-red-300 border-red-500/40";
    case "CANCELLED":
      return "bg-zinc-500/15 text-zinc-400 border-zinc-500/40";
    default:
      return "bg-secondary text-foreground border-border";
  }
}

export const PublishingPage: React.FC = () => {
  const [searchParams] = useSearchParams();
  const initialClipId = searchParams.get("clipId") || "";

  const [jobs, setJobs] = useState<PublishJob[]>([]);
  const [clips, setClips] = useState<Clip[]>([]);
  const [selectedClipId, setSelectedClipId] = useState<string>(initialClipId);
  const [prepareYoutube, setPrepareYoutube] = useState<boolean>(true);
  const [prepareInstagram, setPrepareInstagram] = useState<boolean>(true);
  const [loading, setLoading] = useState<boolean>(true);
  const [preparing, setPreparing] = useState<boolean>(false);
  const [busyJobId, setBusyJobId] = useState<string | null>(null);
  const [openRightsJobId, setOpenRightsJobId] = useState<string | null>(null);
  const [manualPkg, setManualPkg] = useState<ManualPublishPackage | null>(null);
  const [scheduleInputs, setScheduleInputs] = useState<Record<string, string>>({});
  const [drafts, setDrafts] = useState<Record<string, TargetDraftState>>({});
  const [bannerMsg, setBannerMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const syncDraftsFromJobs = (jobList: PublishJob[]) => {
    setDrafts((prev) => {
      const next: Record<string, TargetDraftState> = { ...prev };
      for (const job of jobList) {
        for (const t of job.targets) {
          if (!next[t.id] || t.status === "PUBLISHED") {
            next[t.id] = {
              title: t.title || "",
              caption: t.caption || "",
              description: t.description || "",
              tagsText: (t.tags || []).join(", "),
              hashtagsText: (t.hashtags || []).join(" "),
              categoryId: t.category_id || "22",
              privacyStatus: t.privacy_status || "private",
              madeForKids: Boolean(t.made_for_kids),
            };
          }
        }
      }
      return next;
    });
  };

  const loadAll = useCallback(async (signal?: AbortSignal) => {
    try {
      setLoading(true);
      const [jobsRes, clipsRes] = await Promise.all([
        api.publishing.listJobs(undefined, signal),
        api.clips.list({ limit: 50 }, signal),
      ]);
      const loadedJobs = jobsRes.jobs || [];
      setJobs(loadedJobs);
      syncDraftsFromJobs(loadedJobs);
      const completedClips = (clipsRes.items || []).filter((c) => c.status === "COMPLETED");
      setClips(completedClips);
      setSelectedClipId((curr) => curr || initialClipId || completedClips[0]?.id || "");
    } catch {
      // Non-fatal in unit tests or offline
    } finally {
      setLoading(false);
    }
  }, [initialClipId]);

  useEffect(() => {
    const controller = new AbortController();
    loadAll(controller.signal);
    return () => controller.abort();
  }, [loadAll]);

  const handlePrepareJob = async () => {
    if (!selectedClipId) {
      setErrorMsg("Select a completed clip first.");
      return;
    }
    const platforms: string[] = [];
    if (prepareYoutube) platforms.push("youtube");
    if (prepareInstagram) platforms.push("instagram");
    if (platforms.length === 0) {
      setErrorMsg("Select at least one platform (YouTube or Instagram).");
      return;
    }

    try {
      setPreparing(true);
      setErrorMsg(null);
      setBannerMsg(null);
      const created = await api.publishing.createJob({
        clip_id: selectedClipId,
        platforms,
        schedule_mode: "MANUAL",
      });
      setBannerMsg(`Prepared publishing metadata & rights check for '${created.clip_title || created.clip_id}'.`);
      await loadAll();
    } catch (err: unknown) {
      setErrorMsg(err instanceof ClipslyApiError ? err.detail : "Failed preparing publishing job.");
    } finally {
      setPreparing(false);
    }
  };

  const handleSaveTarget = async (job: PublishJob, target: PublishPlatformTarget) => {
    const d = drafts[target.id];
    if (!d) return;
    try {
      setBusyJobId(job.id);
      setErrorMsg(null);
      const updated = await api.publishing.updateTarget(job.id, target.id, {
        title: target.platform === "youtube" ? d.title : undefined,
        caption: target.platform === "instagram" ? d.caption : undefined,
        description: target.platform === "youtube" ? d.description : undefined,
        tags: target.platform === "youtube" ? d.tagsText.split(",").map((s) => s.trim()).filter(Boolean) : undefined,
        hashtags: d.hashtagsText.split(/\s+/).map((s) => s.trim()).filter(Boolean),
        category_id: target.platform === "youtube" ? d.categoryId : undefined,
        privacy_status: target.platform === "youtube" ? d.privacyStatus : undefined,
        made_for_kids: target.platform === "youtube" ? d.madeForKids : undefined,
      });
      setJobs((prev) => prev.map((j) => (j.id === updated.id ? updated : j)));
      setBannerMsg(`Saved ${target.platform.toUpperCase()} metadata & verified mandatory disclaimer.`);
    } catch (err: unknown) {
      setErrorMsg(err instanceof ClipslyApiError ? err.detail : "Failed saving target metadata.");
    } finally {
      setBusyJobId(null);
    }
  };

  const handleRegenerate = async (jobId: string, platform?: string) => {
    try {
      setBusyJobId(jobId);
      setErrorMsg(null);
      const updated = await api.publishing.regenerateMetadata(jobId, platform);
      setJobs((prev) => prev.map((j) => (j.id === updated.id ? updated : j)));
      for (const t of updated.targets) {
        setDrafts((prev) => ({
          ...prev,
          [t.id]: {
            title: t.title || "",
            caption: t.caption || "",
            description: t.description || "",
            tagsText: (t.tags || []).join(", "),
            hashtagsText: (t.hashtags || []).join(" "),
            categoryId: t.category_id || "22",
            privacyStatus: t.privacy_status || "private",
            madeForKids: Boolean(t.made_for_kids),
          },
        }));
      }
      setBannerMsg("Regenerated transcript-grounded metadata while preserving mandatory disclaimer.");
    } catch (err: unknown) {
      setErrorMsg(err instanceof ClipslyApiError ? err.detail : "Metadata regeneration failed.");
    } finally {
      setBusyJobId(null);
    }
  };

  const handlePublishAction = async (
    jobId: string,
    mode: "IMMEDIATE" | "SCHEDULED",
    retryFailedOnly = false
  ) => {
    try {
      setBusyJobId(jobId);
      setErrorMsg(null);
      let scheduledIso: string | undefined;
      if (mode === "SCHEDULED") {
        const rawLocal = scheduleInputs[jobId];
        if (!rawLocal) {
          setErrorMsg("Pick a future date and time before scheduling.");
          setBusyJobId(null);
          return;
        }
        scheduledIso = new Date(rawLocal).toISOString();
      }
      const updated = await api.publishing.publishJob(jobId, {
        mode,
        scheduled_for: scheduledIso,
        retry_failed_only: retryFailedOnly,
      });
      setJobs((prev) => prev.map((j) => (j.id === updated.id ? updated : j)));
      setBannerMsg(
        mode === "SCHEDULED"
          ? "Upload scheduled in local queue. Keep Clipsly running at scheduled time."
          : retryFailedOnly
            ? "Retrying failed platform targets only."
            : "Publishing started in background queue."
      );
    } catch (err: unknown) {
      setErrorMsg(err instanceof ClipslyApiError ? err.detail : "Unable to trigger publish action.");
      await loadAll();
    } finally {
      setBusyJobId(null);
    }
  };

  const handleCancelJob = async (jobId: string) => {
    try {
      setBusyJobId(jobId);
      const updated = await api.publishing.cancelJob(jobId);
      setJobs((prev) => prev.map((j) => (j.id === updated.id ? updated : j)));
      setBannerMsg("Cancelled remaining pending/uploading platform targets.");
    } catch (err: unknown) {
      setErrorMsg(err instanceof ClipslyApiError ? err.detail : "Cancel failed.");
    } finally {
      setBusyJobId(null);
    }
  };

  const handleLoadManualPackage = async (jobId: string) => {
    try {
      setErrorMsg(null);
      const pkg = await api.publishing.getManualPackage(jobId);
      setManualPkg(pkg);
    } catch (err: unknown) {
      setErrorMsg(err instanceof ClipslyApiError ? err.detail : "Failed loading manual copy package.");
    }
  };

  const copyText = (text: string, label: string) => {
    navigator.clipboard?.writeText(text).catch(() => {});
    setBannerMsg(`Copied ${label} to clipboard.`);
  };

  const queueJobs = jobs.filter((j) => j.overall_status !== "PUBLISHED");
  const historyJobs = jobs.filter(
    (j) => j.overall_status === "PUBLISHED" || j.targets.some((t) => t.status === "PUBLISHED")
  );
  const reviewCount = jobs.filter((j) => j.overall_status === "REVIEW_REQUIRED").length;
  const scheduledCount = jobs.filter((j) => j.overall_status === "SCHEDULED").length;
  const failedCount = jobs.filter((j) => j.targets.some((t) => t.status === "FAILED")).length;

  return (
    <PageContainer
      title="Social Publishing Workstation"
      description="Review copyright checklists, customize YouTube Shorts & Hinglish Instagram Reels metadata, enforce mandatory disclaimers, and manage scheduled uploads."
      action={
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={() => loadAll()} disabled={loading} className="h-8 text-xs gap-1.5">
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            Refresh
          </Button>
          <Button asChild variant="outline" size="sm" className="h-8 text-xs">
            <Link to="/settings">Social &amp; OAuth Settings</Link>
          </Button>
        </div>
      }
    >
      {/* KPI Strip */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 mb-5">
        <Card className="p-3 bg-card/70">
          <p className="text-[11px] text-muted-foreground">Active Queue</p>
          <p className="text-xl font-bold font-mono text-foreground">{queueJobs.length}</p>
        </Card>
        <Card className="p-3 bg-card/70">
          <p className="text-[11px] text-amber-300">Needs Rights Review</p>
          <p className="text-xl font-bold font-mono text-amber-300" data-testid="kpi-rights-review">{reviewCount}</p>
        </Card>
        <Card className="p-3 bg-card/70">
          <p className="text-[11px] text-violet-300">Scheduled</p>
          <p className="text-xl font-bold font-mono text-violet-300">{scheduledCount}</p>
        </Card>
        <Card className="p-3 bg-card/70">
          <p className="text-[11px] text-emerald-300">Published / Failed</p>
          <p className="text-xl font-bold font-mono text-foreground">
            <span className="text-emerald-300">{historyJobs.length}</span> /{" "}
            <span className="text-red-300">{failedCount}</span>
          </p>
        </Card>
      </div>

      {/* Prepare Clip Bar */}
      <Card className="mb-5 border-primary/30 bg-primary/5" data-testid="prepare-publish-card">
        <CardContent className="p-4 flex flex-wrap items-end gap-3 text-xs">
          <div className="flex-1 min-w-[240px] space-y-1">
            <label htmlFor="publish-clip-select" className="font-medium text-foreground block">
              Select Completed Clip to Prepare Captions, Disclaimer &amp; Rights Check
            </label>
            <select
              id="publish-clip-select"
              data-testid="prepare-clip-select"
              value={selectedClipId}
              onChange={(e) => setSelectedClipId(e.target.value)}
              className="w-full h-9 rounded-md border border-border bg-background px-2.5 text-xs text-foreground"
            >
              {clips.length === 0 ? (
                <option value="">No completed clips found</option>
              ) : (
                clips.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.title} ({Math.round(c.duration_ms / 1000)}s · {c.conversion_mode})
                  </option>
                ))
              )}
            </select>
          </div>

          <div className="flex items-center gap-3 pb-1.5">
            <label className="flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                data-testid="prepare-youtube-checkbox"
                checked={prepareYoutube}
                onChange={(e) => setPrepareYoutube(e.target.checked)}
                className="accent-primary"
              />
              <Youtube className="h-3.5 w-3.5 text-red-400" />
              <span>YouTube</span>
            </label>
            <label className="flex items-center gap-1.5 cursor-pointer">
              <input
                type="checkbox"
                data-testid="prepare-instagram-checkbox"
                checked={prepareInstagram}
                onChange={(e) => setPrepareInstagram(e.target.checked)}
                className="accent-primary"
              />
              <Instagram className="h-3.5 w-3.5 text-pink-400" />
              <span>Instagram</span>
            </label>
          </div>

          <Button
            type="button"
            size="sm"
            onClick={handlePrepareJob}
            disabled={preparing || !selectedClipId}
            data-testid="prepare-publish-job-btn"
            className="h-9 text-xs gap-1.5"
          >
            <Sparkles className="h-3.5 w-3.5" />
            {preparing ? "Preparing Metadata..." : "Prepare Publishing Draft"}
          </Button>
        </CardContent>
      </Card>

      {bannerMsg && (
        <div className="mb-4 p-3 rounded-lg border border-emerald-500/40 bg-emerald-500/10 text-xs text-emerald-200 flex items-center gap-2" data-testid="publishing-banner">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>{bannerMsg}</span>
        </div>
      )}
      {errorMsg && (
        <div className="mb-4 p-3 rounded-lg border border-destructive/40 bg-destructive/10 text-xs text-destructive flex items-center gap-2" data-testid="publishing-error">
          <AlertCircle className="h-4 w-4 shrink-0" />
          <span>{errorMsg}</span>
        </div>
      )}

      {/* Manual Fallback Package Drawer */}
      {manualPkg && (
        <Card className="mb-5 border-blue-500/40 bg-blue-500/5" data-testid="manual-publish-package-card">
          <CardHeader className="pb-2">
            <div className="flex items-center justify-between">
              <CardTitle className="text-sm">Manual Publishing Fallback Package — {manualPkg.clip_title || manualPkg.clip_id}</CardTitle>
              <Button variant="ghost" size="sm" onClick={() => setManualPkg(null)} className="h-7 text-xs">Close</Button>
            </div>
            <CardDescription className="text-xs">
              Download your subtitled MP4 export and copy platform-tailored titles, captions, tags, and disclaimers manually.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            {manualPkg.download_url && (
              <Button asChild size="sm" variant="outline" className="h-8 text-xs gap-1.5">
                <a href={manualPkg.download_url} download>
                  <Download className="h-3.5 w-3.5" /> Download Exported MP4
                </a>
              </Button>
            )}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {manualPkg.platforms.youtube && (
                <div className="p-3 rounded border border-border bg-background/80 space-y-2">
                  <div className="flex justify-between items-center">
                    <strong className="text-foreground">YouTube Description + Disclaimer</strong>
                    <Button size="sm" variant="ghost" onClick={() => copyText(manualPkg.platforms.youtube.description || "", "YouTube Description")} className="h-7 text-[11px] gap-1">
                      <ClipboardCopy className="h-3 w-3" /> Copy
                    </Button>
                  </div>
                  <p className="font-mono text-[11px] whitespace-pre-wrap text-muted-foreground">{manualPkg.platforms.youtube.title}</p>
                  <p className="font-mono text-[11px] whitespace-pre-wrap text-muted-foreground max-h-36 overflow-y-auto">{manualPkg.platforms.youtube.description}</p>
                </div>
              )}
              {manualPkg.platforms.instagram && (
                <div className="p-3 rounded border border-border bg-background/80 space-y-2">
                  <div className="flex justify-between items-center">
                    <strong className="text-foreground">Instagram Reels Caption</strong>
                    <Button size="sm" variant="ghost" onClick={() => copyText(manualPkg.platforms.instagram.caption || "", "Instagram Caption")} className="h-7 text-[11px] gap-1">
                      <ClipboardCopy className="h-3 w-3" /> Copy
                    </Button>
                  </div>
                  <p className="font-mono text-[11px] whitespace-pre-wrap text-muted-foreground max-h-40 overflow-y-auto">{manualPkg.platforms.instagram.caption}</p>
                </div>
              )}
            </div>
          </CardContent>
        </Card>
      )}

      <Tabs defaultValue="queue" className="space-y-4">
        <TabsList>
          <TabsTrigger value="queue" data-testid="tab-publishing-queue">
            Publishing Queue ({queueJobs.length})
          </TabsTrigger>
          <TabsTrigger value="history" data-testid="tab-published-history">
            Published History ({historyJobs.length})
          </TabsTrigger>
        </TabsList>

        <TabsContent value="queue" className="space-y-4">
          {queueJobs.length === 0 ? (
            <Card className="p-8 text-center text-xs text-muted-foreground">
              No queued or draft publishing jobs. Select a completed clip above to prepare captions, disclaimers, and rights review.
            </Card>
          ) : (
            queueJobs.map((job) => {
              const rightsOk = job.rights_status_snapshot === "RIGHTS_CONFIRMED";
              const hasFailed = job.targets.some((t) => t.status === "FAILED");
              return (
                <Card key={job.id} className="border-border/80" data-testid={`publish-job-card-${job.id}`}>
                  <CardHeader className="pb-3 border-b border-border/50">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <CardTitle className="text-sm">{job.clip_title || `Clip ${job.clip_id.slice(0, 8)}`}</CardTitle>
                          <Badge variant="outline" className={`text-[10px] font-mono ${statusBadgeClass(job.overall_status)}`}>
                            {job.overall_status}
                          </Badge>
                          <Badge
                            variant="outline"
                            className={`text-[10px] font-mono ${
                              rightsOk
                                ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/40"
                                : "bg-amber-500/15 text-amber-300 border-amber-500/40"
                            }`}
                          >
                            {rightsOk ? <ShieldCheck className="h-3 w-3 mr-1" /> : <ShieldAlert className="h-3 w-3 mr-1" />}
                            {job.rights_status_snapshot}
                          </Badge>
                        </div>
                        <CardDescription className="text-[11px] font-mono">
                          Job {job.id.slice(0, 8)} · Clip{" "}
                          <Link to={`/studio/${job.clip_id}`} className="text-primary underline">
                            Open in Studio
                          </Link>
                          {job.scheduled_for ? ` · Scheduled: ${new Date(job.scheduled_for).toLocaleString()}` : ""}
                        </CardDescription>
                      </div>

                      <div className="flex flex-wrap items-center gap-2">
                        <Button
                          size="sm"
                          variant={rightsOk ? "outline" : "default"}
                          onClick={() => setOpenRightsJobId(openRightsJobId === job.id ? null : job.id)}
                          data-testid={`review-rights-btn-${job.id}`}
                          className="h-8 text-xs gap-1.5"
                        >
                          <ShieldAlert className="h-3.5 w-3.5" />
                          {openRightsJobId === job.id ? "Hide Rights Checklist" : "Rights Review"}
                        </Button>

                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => handleLoadManualPackage(job.id)}
                          data-testid={`manual-package-btn-${job.id}`}
                          className="h-8 text-xs gap-1.5"
                        >
                          <Download className="h-3.5 w-3.5" />
                          Manual Copy Package
                        </Button>

                        {hasFailed && (
                          <Button
                            size="sm"
                            variant="outline"
                            disabled={busyJobId === job.id}
                            onClick={() => handlePublishAction(job.id, "IMMEDIATE", true)}
                            data-testid={`retry-failed-btn-${job.id}`}
                            className="h-8 text-xs gap-1.5"
                          >
                            <RotateCcw className="h-3.5 w-3.5" />
                            Retry Failed Only
                          </Button>
                        )}

                        <Button
                          size="sm"
                          disabled={busyJobId === job.id}
                          onClick={() => handlePublishAction(job.id, "IMMEDIATE", false)}
                          data-testid={`publish-now-btn-${job.id}`}
                          className="h-8 text-xs gap-1.5"
                        >
                          <UploadCloud className="h-3.5 w-3.5" />
                          Publish Now
                        </Button>

                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={busyJobId === job.id}
                          onClick={() => handleCancelJob(job.id)}
                          className="h-8 text-xs text-muted-foreground hover:text-destructive gap-1"
                        >
                          <XCircle className="h-3.5 w-3.5" />
                          Cancel
                        </Button>
                      </div>
                    </div>

                    {/* Schedule controls row */}
                    <div className="flex flex-wrap items-center gap-2 pt-2 text-[11px]">
                      <CalendarClock className="h-3.5 w-3.5 text-violet-300" />
                      <span className="text-muted-foreground">Schedule (Local Scheduler requires Clipsly running):</span>
                      <input
                        type="datetime-local"
                        value={scheduleInputs[job.id] || ""}
                        onChange={(e) => setScheduleInputs((prev) => ({ ...prev, [job.id]: e.target.value }))}
                        className="h-7 rounded border border-border bg-background px-2 text-xs text-foreground"
                      />
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={busyJobId === job.id}
                        onClick={() => handlePublishAction(job.id, "SCHEDULED", false)}
                        data-testid={`schedule-btn-${job.id}`}
                        className="h-7 text-[11px]"
                      >
                        Schedule Upload
                      </Button>
                    </div>
                  </CardHeader>

                  <CardContent className="p-4 space-y-4">
                    {openRightsJobId === job.id && (
                      <RightsReviewPanel
                        clipId={job.clip_id}
                        clipTitle={job.clip_title}
                        onUpdated={() => loadAll()}
                      />
                    )}

                    <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                      {job.targets.map((target) => {
                        const d = drafts[target.id];
                        const isPublished = target.status === "PUBLISHED";
                        return (
                          <div
                            key={target.id}
                            className="p-3.5 rounded-lg border border-border/70 bg-secondary/20 space-y-3 text-xs"
                            data-testid={`platform-target-${target.platform}`}
                          >
                            <div className="flex items-center justify-between gap-2">
                              <div className="flex items-center gap-2 font-semibold text-foreground">
                                {target.platform === "youtube" ? (
                                  <Youtube className="h-4 w-4 text-red-400" />
                                ) : (
                                  <Instagram className="h-4 w-4 text-pink-400" />
                                )}
                                <span className="uppercase">{target.platform}</span>
                                {target.account_name && (
                                  <span className="text-[11px] font-normal text-muted-foreground">
                                    ({target.account_name})
                                  </span>
                                )}
                              </div>
                              <Badge variant="outline" className={`text-[10px] font-mono ${statusBadgeClass(target.status)}`}>
                                {target.status}
                              </Badge>
                            </div>

                            {target.status === "UPLOADING" && (
                              <Progress value={target.progress_percent} className="h-1.5" />
                            )}

                            {target.error_message && (
                              <p className="p-2 rounded border border-red-500/30 bg-red-500/10 text-[11px] text-red-200">
                                {target.error_message}
                              </p>
                            )}

                            {target.external_url && (
                              <a
                                href={target.external_url}
                                target="_blank"
                                rel="noreferrer"
                                className="inline-flex items-center gap-1 text-emerald-300 underline font-mono text-[11px]"
                              >
                                <ExternalLink className="h-3 w-3" /> {target.external_url}
                              </a>
                            )}

                            {d && target.platform === "youtube" && (
                              <div className="space-y-2">
                                <div className="space-y-1">
                                  <label className="text-[11px] text-muted-foreground block">YouTube Shorts Title</label>
                                  <input
                                    type="text"
                                    disabled={isPublished}
                                    value={d.title}
                                    onChange={(e) =>
                                      setDrafts((prev) => ({
                                        ...prev,
                                        [target.id]: { ...d, title: e.target.value },
                                      }))
                                    }
                                    className="w-full h-8 rounded border border-border bg-background px-2 text-xs"
                                  />
                                </div>

                                <div className="grid grid-cols-2 gap-2">
                                  <div className="space-y-1">
                                    <label className="text-[11px] text-muted-foreground block">Privacy</label>
                                    <select
                                      disabled={isPublished}
                                      value={d.privacyStatus}
                                      onChange={(e) =>
                                        setDrafts((prev) => ({
                                          ...prev,
                                          [target.id]: { ...d, privacyStatus: e.target.value },
                                        }))
                                      }
                                      className="w-full h-8 rounded border border-border bg-background px-2 text-xs"
                                    >
                                      <option value="private">Private</option>
                                      <option value="unlisted">Unlisted</option>
                                      <option value="public">Public</option>
                                    </select>
                                  </div>
                                  <div className="space-y-1">
                                    <label className="text-[11px] text-muted-foreground block">Category</label>
                                    <select
                                      disabled={isPublished}
                                      value={d.categoryId}
                                      onChange={(e) =>
                                        setDrafts((prev) => ({
                                          ...prev,
                                          [target.id]: { ...d, categoryId: e.target.value },
                                        }))
                                      }
                                      className="w-full h-8 rounded border border-border bg-background px-2 text-xs"
                                    >
                                      {YOUTUBE_CATEGORIES.map((c) => (
                                        <option key={c.id} value={c.id}>{c.label}</option>
                                      ))}
                                    </select>
                                  </div>
                                </div>

                                <div className="space-y-1">
                                  <div className="flex items-center justify-between">
                                    <label className="text-[11px] text-muted-foreground">Description (Mandatory Disclaimer Locked)</label>
                                    {target.disclaimer_attached && (
                                      <Badge variant="outline" className="text-[9px] text-emerald-300 border-emerald-500/40">
                                        Disclaimer Attached
                                      </Badge>
                                    )}
                                  </div>
                                  <textarea
                                    rows={4}
                                    disabled={isPublished}
                                    value={d.description}
                                    onChange={(e) =>
                                      setDrafts((prev) => ({
                                        ...prev,
                                        [target.id]: { ...d, description: e.target.value },
                                      }))
                                    }
                                    className="w-full rounded border border-border bg-background p-2 text-xs font-mono"
                                  />
                                </div>

                                <div className="space-y-1">
                                  <label className="text-[11px] text-muted-foreground block">Tags (comma-separated)</label>
                                  <input
                                    type="text"
                                    disabled={isPublished}
                                    value={d.tagsText}
                                    onChange={(e) =>
                                      setDrafts((prev) => ({
                                        ...prev,
                                        [target.id]: { ...d, tagsText: e.target.value },
                                      }))
                                    }
                                    className="w-full h-8 rounded border border-border bg-background px-2 text-xs font-mono"
                                  />
                                </div>
                              </div>
                            )}

                            {d && target.platform === "instagram" && (
                              <div className="space-y-2">
                                <div className="space-y-1">
                                  <label className="text-[11px] text-muted-foreground block">
                                    Instagram Reels Caption &amp; Hashtags (Hinglish / English / Hindi)
                                  </label>
                                  <textarea
                                    rows={5}
                                    disabled={isPublished}
                                    value={d.caption}
                                    onChange={(e) =>
                                      setDrafts((prev) => ({
                                        ...prev,
                                        [target.id]: { ...d, caption: e.target.value },
                                      }))
                                    }
                                    className="w-full rounded border border-border bg-background p-2 text-xs"
                                  />
                                </div>
                                {!target.temp_media_host_consent && (
                                  <p className="text-[11px] text-amber-200/90 bg-amber-500/5 border border-amber-500/30 rounded p-2">
                                    Direct Instagram API publishing requires Professional account + HTTPS media consent in Settings, or use Manual Copy Package above.
                                  </p>
                                )}
                              </div>
                            )}

                            {target.thumbnail_recommendation && (
                              <p className="text-[11px] text-muted-foreground bg-background/60 border border-border/50 rounded p-2">
                                <strong className="text-foreground">Thumbnail Tip:</strong> {target.thumbnail_recommendation}
                              </p>
                            )}

                            {!isPublished && (
                              <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
                                <Button
                                  size="sm"
                                  variant="ghost"
                                  disabled={busyJobId === job.id}
                                  onClick={() => handleRegenerate(job.id, target.platform)}
                                  className="h-7 text-[11px] gap-1"
                                >
                                  <Sparkles className="h-3 w-3" /> Regenerate AI Copy
                                </Button>
                                <Button
                                  size="sm"
                                  variant="outline"
                                  disabled={busyJobId === job.id}
                                  onClick={() => handleSaveTarget(job, target)}
                                  className="h-7 text-[11px] gap-1"
                                >
                                  <Send className="h-3 w-3" /> Save Metadata
                                </Button>
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </CardContent>
                </Card>
              );
            })
          )}
        </TabsContent>

        <TabsContent value="history" className="space-y-3">
          {historyJobs.length === 0 ? (
            <Card className="p-8 text-center text-xs text-muted-foreground">
              No published posts recorded yet.
            </Card>
          ) : (
            historyJobs.map((job) => (
              <Card key={`hist-${job.id}`} className="p-4 space-y-2 text-xs" data-testid={`published-history-card-${job.id}`}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <strong className="text-sm text-foreground">{job.clip_title || job.clip_id}</strong>
                  <Badge variant="outline" className={`text-[10px] font-mono ${statusBadgeClass(job.overall_status)}`}>
                    {job.overall_status}
                  </Badge>
                </div>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                  {job.targets
                    .filter((t) => t.status === "PUBLISHED")
                    .map((t) => (
                      <div key={`ht-${t.id}`} className="p-2.5 rounded border border-emerald-500/30 bg-emerald-500/5 space-y-1">
                        <div className="flex items-center justify-between">
                          <span className="font-semibold uppercase text-emerald-300">{t.platform}</span>
                          <span className="text-[11px] text-muted-foreground font-mono">
                            {t.published_at ? new Date(t.published_at).toLocaleString() : ""}
                          </span>
                        </div>
                        {t.external_url && (
                          <a href={t.external_url} target="_blank" rel="noreferrer" className="text-emerald-200 underline font-mono block truncate">
                            {t.external_url}
                          </a>
                        )}
                        <p className="text-[11px] text-muted-foreground">
                          Disclaimer attached: {t.disclaimer_attached ? "Yes (Verified)" : "No"}
                        </p>
                      </div>
                    ))}
                </div>
              </Card>
            ))
          )}
        </TabsContent>
      </Tabs>
    </PageContainer>
  );
};
