import React, { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  HardDrive,
  ArrowLeft,
  FolderCheck,
  RefreshCw,
  AlertTriangle,
  Film,
  Scissors,
  Download,
} from "lucide-react";
import { PageContainer } from "../../components/layout/PageContainer";
import { Card, CardHeader, CardTitle, CardDescription, CardContent } from "../../components/ui/card";
import { Button } from "../../components/ui/button";
import { StorageUsageBar } from "../../components/workstation/StorageUsageBar";
import { api } from "../../services/api";
import { DashboardSummary } from "../../types/api";

function formatBytes(bytes: number): string {
  if (bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.floor(Math.log(bytes) / Math.log(1024));
  return `${(bytes / Math.pow(1024, i)).toFixed(1)} ${units[i]}`;
}

export const StoragePage: React.FC = () => {
  const [dashboard, setDashboard] = useState<DashboardSummary | null>(null);
  const [clipsBytes, setClipsBytes] = useState<number>(0);
  const [exportsBytes, setExportsBytes] = useState<number>(0);
  const [exportsCount, setExportsCount] = useState<number>(0);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const loadStorageTelemetry = useCallback(async (signal?: AbortSignal) => {
    setIsLoading(true);
    setError(null);
    try {
      const [dashRes, clipsRes, exportsRes] = await Promise.allSettled([
        api.system.getDashboard(signal),
        api.clips.list({ limit: 100 }, signal),
        api.exports.list({ limit: 100 }, signal),
      ]);

      if (signal?.aborted) {
        return;
      }

      if (dashRes.status === "fulfilled") {
        setDashboard(dashRes.value);
      } else if (!(dashRes.reason instanceof Error && dashRes.reason.name === "AbortError")) {
        setError("Failed to fetch live workstation storage diagnostics.");
      }

      if (clipsRes.status === "fulfilled") {
        const sumClips = clipsRes.value.items.reduce(
          (acc, c) => acc + (c.file_size_bytes || 0),
          0
        );
        setClipsBytes(sumClips);
      }

      if (exportsRes.status === "fulfilled") {
        setExportsCount(exportsRes.value.total);
        const sumExports = exportsRes.value.items.reduce(
          (acc, e) => acc + (e.file_size_bytes || 0),
          0
        );
        setExportsBytes(sumExports);
      }
    } finally {
      if (!signal?.aborted) {
        setIsLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    loadStorageTelemetry(controller.signal);
    return () => controller.abort();
  }, [loadStorageTelemetry]);

  const storage = dashboard?.storage;
  const counts = dashboard?.counts;
  const dbConnected = dashboard?.system.database_connected ?? false;

  return (
    <PageContainer
      title="Storage Management"
      description="Inspect live local SSD capacity across uploads, clips, exports, and SQLite WAL storage."
      action={
        <div className="flex items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            className="gap-2"
            onClick={() => loadStorageTelemetry()}
            disabled={isLoading}
          >
            <RefreshCw className={`h-3.5 w-3.5 ${isLoading ? "animate-spin" : ""}`} />
            Refresh
          </Button>
          <Button asChild variant="outline" size="sm" className="gap-2">
            <Link to="/settings">
              <ArrowLeft className="h-3.5 w-3.5" />
              Back to Settings
            </Link>
          </Button>
        </div>
      }
    >
      {error && (
        <div className="mb-4 p-3 rounded-xl border border-destructive/30 bg-destructive/10 text-xs text-destructive flex items-center gap-2">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
        <Card className="md:col-span-2">
          <CardHeader>
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <HardDrive className="h-4 w-4 text-primary" />
                <CardTitle className="text-sm">SSD Capacity &amp; Allocation</CardTitle>
              </div>
              <span
                className={`text-xs font-mono ${
                  storage?.is_critical ? "text-destructive font-semibold" : "text-emerald-400"
                }`}
                data-testid="storage-free-readout"
              >
                {storage ? `${storage.ssd_free_gb.toFixed(1)} GB Free` : isLoading ? "Checking..." : "--"}
              </span>
            </div>
            <CardDescription className="truncate font-mono text-[11px]">
              {storage?.storage_path || "storage/ (local SSD partition)"}
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            {storage ? (
              <StorageUsageBar
                freeSpaceGb={storage.ssd_free_gb}
                totalSpaceGb={storage.ssd_total_gb}
                minSafeFreeSpaceGb={10}
              />
            ) : (
              <div className="h-10 rounded-lg bg-secondary/40 animate-pulse" />
            )}

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 pt-2">
              <div className="p-3 rounded-xl bg-secondary/40 border border-border/60 space-y-1">
                <p className="text-xs font-medium text-foreground">Uploaded Videos</p>
                <p className="text-[11px] text-muted-foreground font-mono">storage/uploads/</p>
                <p className="text-xs text-muted-foreground pt-1" data-testid="storage-uploads-stat">
                  {counts ? `${counts.total_videos} videos (${formatBytes(storage?.clipsly_storage_bytes || 0)})` : "--"}
                </p>
              </div>

              <div className="p-3 rounded-xl bg-secondary/40 border border-border/60 space-y-1">
                <p className="text-xs font-medium text-foreground">Exported MP4s</p>
                <p className="text-[11px] text-muted-foreground font-mono">storage/exports/</p>
                <p className="text-xs text-muted-foreground pt-1" data-testid="storage-exports-stat">
                  {counts
                    ? `${counts.completed_exports} completed / ${exportsCount} jobs (${formatBytes(exportsBytes)})`
                    : "--"}
                </p>
              </div>

              <div className="p-3 rounded-xl bg-secondary/40 border border-border/60 space-y-1">
                <p className="text-xs font-medium text-foreground">Clips &amp; Transcripts</p>
                <p className="text-[11px] text-muted-foreground font-mono">storage/clips/ &amp; subtitles/</p>
                <p className="text-xs text-muted-foreground pt-1" data-testid="storage-clips-stat">
                  {counts
                    ? `${counts.total_clips} clips (${formatBytes(clipsBytes)}), ${counts.total_transcripts} transcripts`
                    : "--"}
                </p>
              </div>

              <div className="p-3 rounded-xl bg-secondary/40 border border-border/60 space-y-1">
                <p className="text-xs font-medium text-foreground">SQLite WAL Database</p>
                <p className="text-[11px] text-muted-foreground font-mono">data/clipsly.db</p>
                <p
                  className={`text-xs pt-1 ${dbConnected ? "text-emerald-400" : "text-amber-400"}`}
                  data-testid="storage-db-status"
                >
                  {dashboard ? (dbConnected ? "WAL Mode Connected" : "Database Offline") : "--"}
                </p>
              </div>
            </div>
          </CardContent>
        </Card>

        {/* Maintenance & Cleanup Navigation */}
        <Card>
          <CardHeader>
            <div className="flex items-center gap-2">
              <FolderCheck className="h-4 w-4 text-emerald-400" />
              <CardTitle className="text-sm">Storage Lifecycle</CardTitle>
            </div>
            <CardDescription>Manage local media retention safely.</CardDescription>
          </CardHeader>
          <CardContent className="space-y-2.5">
            <Button asChild variant="outline" size="sm" className="w-full justify-start gap-2 text-xs">
              <Link to="/videos">
                <Film className="h-3.5 w-3.5 text-primary" />
                Manage Source Videos
              </Link>
            </Button>
            <Button asChild variant="outline" size="sm" className="w-full justify-start gap-2 text-xs">
              <Link to="/clips">
                <Scissors className="h-3.5 w-3.5 text-violet-400" />
                Manage Generated Clips
              </Link>
            </Button>
            <Button asChild variant="outline" size="sm" className="w-full justify-start gap-2 text-xs">
              <Link to="/exports">
                <Download className="h-3.5 w-3.5 text-emerald-400" />
                Manage Burned Exports
              </Link>
            </Button>
            <p className="text-[11px] text-muted-foreground pt-1 leading-relaxed">
              Temporary scratch buffers in <code className="text-foreground font-mono">storage/temp/</code> are
              cleaned automatically upon job completion, cancellation, and backend startup recovery.
            </p>
          </CardContent>
        </Card>
      </div>
    </PageContainer>
  );
};
