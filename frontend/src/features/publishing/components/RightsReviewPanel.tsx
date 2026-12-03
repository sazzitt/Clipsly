import React, { useEffect, useRef, useState } from "react";
import { ShieldAlert, ShieldCheck, CheckCircle2, FileCheck2 } from "lucide-react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Badge } from "../../../components/ui/badge";
import { Button } from "../../../components/ui/button";
import { api, ClipslyApiError } from "../../../services/api";
import type { ClipRightsReview, SourceOwnership } from "../../../types/api";

interface RightsReviewPanelProps {
  clipId: string;
  clipTitle?: string | null;
  onUpdated?: (review: ClipRightsReview) => void;
}

export const RightsReviewPanel: React.FC<RightsReviewPanelProps> = ({
  clipId,
  clipTitle,
  onUpdated,
}) => {
  const [review, setReview] = useState<ClipRightsReview | null>(null);
  const [ownership, setOwnership] = useState<SourceOwnership>("UNKNOWN");
  const [confirmed, setConfirmed] = useState<boolean>(false);
  const [thirdFootage, setThirdFootage] = useState<boolean>(false);
  const [thirdMusic, setThirdMusic] = useState<boolean>(false);
  const [attributionNotes, setAttributionNotes] = useState<string>("");
  const [licenseNotes, setLicenseNotes] = useState<string>("");
  const [saving, setSaving] = useState<boolean>(false);
  const [loaded, setLoaded] = useState<boolean>(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const dirtyRef = useRef<boolean>(false);

  useEffect(() => {
    dirtyRef.current = false;
    setLoaded(false);
    const controller = new AbortController();
    api.publishing
      .getRights(clipId, controller.signal)
      .then((res) => {
        setReview(res);
        if (!dirtyRef.current) {
          setOwnership(res.source_ownership);
          setConfirmed(res.user_confirmed_rights);
          setThirdFootage(res.third_party_footage);
          setThirdMusic(res.third_party_music);
          setAttributionNotes(res.attribution_notes || "");
          setLicenseNotes(res.license_notes || "");
        }
        setLoaded(true);
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") return;
        setLoaded(true);
      });
    return () => controller.abort();
  }, [clipId]);

  const handleSave = async () => {
    try {
      setSaving(true);
      setErrorMsg(null);
      setStatusMsg(null);
      const updated = await api.publishing.updateRights(clipId, {
        source_ownership: ownership,
        user_confirmed_rights: confirmed,
        third_party_footage: thirdFootage,
        third_party_music: thirdMusic,
        attribution_notes: attributionNotes,
        license_notes: licenseNotes,
      });
      setReview(updated);
      setStatusMsg(`Rights checklist saved (${updated.review_status}).`);
      onUpdated?.(updated);
    } catch (err: unknown) {
      setErrorMsg(err instanceof ClipslyApiError ? err.detail : "Failed saving rights checklist.");
    } finally {
      setSaving(false);
    }
  };

  const badgeTone =
    review?.review_status === "RIGHTS_CONFIRMED"
      ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/40"
      : review?.review_status === "REVIEW_REQUIRED"
        ? "bg-amber-500/15 text-amber-300 border-amber-500/40"
        : "bg-zinc-500/15 text-zinc-300 border-zinc-500/40";

  return (
    <Card className="border-border/80 bg-card/90" data-testid="rights-review-panel">
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            {review?.review_status === "RIGHTS_CONFIRMED" ? (
              <ShieldCheck className="h-4 w-4 text-emerald-400" />
            ) : (
              <ShieldAlert className="h-4 w-4 text-amber-400" />
            )}
            <CardTitle className="text-sm">
              Copyright &amp; Content Rights Checklist {clipTitle ? `— ${clipTitle}` : ""}
            </CardTitle>
          </div>
          <Badge variant="outline" className={`text-[11px] font-mono ${badgeTone}`} data-testid="rights-status-badge">
            {review?.review_status || "RIGHTS_UNKNOWN"}
          </Badge>
        </div>
        <CardDescription className="text-xs">
          Automated publishing stays paused until you verify source ownership, audio clearances, and attribution.
        </CardDescription>
      </CardHeader>

      <CardContent className="space-y-3 text-xs">
        <div className="space-y-1.5">
          <label htmlFor={`rights-ownership-${clipId}`} className="font-medium text-foreground block">
            Source Material Ownership
          </label>
          <select
            id={`rights-ownership-${clipId}`}
            data-testid="rights-ownership-select"
            value={ownership}
            disabled={!loaded || saving}
            onChange={(e) => {
              dirtyRef.current = true;
              setOwnership(e.target.value as SourceOwnership);
            }}
            className="w-full h-9 rounded-md border border-border bg-background px-2.5 text-xs text-foreground disabled:opacity-60"
          >
            <option value="UNKNOWN">Unknown / Unverified (Auto-Publish Blocked)</option>
            <option value="OWN_ORIGINAL">My Original Recording / Content</option>
            <option value="LICENSED_PERMISSION">Licensed or Explicit Creator Permission</option>
            <option value="THIRD_PARTY_COMMENTARY">Third-Party Source with Commentary / Review</option>
          </select>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5 pt-1">
          <label className="flex items-start gap-2 p-2.5 rounded-md border border-border/60 bg-background/60 cursor-pointer">
            <input
              type="checkbox"
              data-testid="rights-third-footage-checkbox"
              checked={thirdFootage}
              onChange={(e) => setThirdFootage(e.target.checked)}
              className="mt-0.5 accent-amber-500"
            />
            <span>
              <strong className="block text-foreground">Contains Third-Party Footage</strong>
              <span className="text-[11px] text-muted-foreground">Requires permission/attribution details below.</span>
            </span>
          </label>

          <label className="flex items-start gap-2 p-2.5 rounded-md border border-border/60 bg-background/60 cursor-pointer">
            <input
              type="checkbox"
              data-testid="rights-third-music-checkbox"
              checked={thirdMusic}
              onChange={(e) => setThirdMusic(e.target.checked)}
              className="mt-0.5 accent-amber-500"
            />
            <span>
              <strong className="block text-foreground">Contains Third-Party Music / Audio</strong>
              <span className="text-[11px] text-muted-foreground">Copyrighted background music may trigger claims.</span>
            </span>
          </label>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <div className="space-y-1">
            <label className="font-medium text-muted-foreground block">Attribution Notes (Optional / Required for 3rd-Party)</label>
            <textarea
              data-testid="rights-attribution-input"
              rows={2}
              value={attributionNotes}
              onChange={(e) => setAttributionNotes(e.target.value)}
              placeholder="e.g., Original speaker credit, interview link, commentary context..."
              className="w-full rounded-md border border-border bg-background p-2 text-xs text-foreground"
            />
          </div>
          <div className="space-y-1">
            <label className="font-medium text-muted-foreground block">License / Permission Notes</label>
            <textarea
              data-testid="rights-license-input"
              rows={2}
              value={licenseNotes}
              onChange={(e) => setLicenseNotes(e.target.value)}
              placeholder="e.g., Written creator license ref or royalty-free track license..."
              className="w-full rounded-md border border-border bg-background p-2 text-xs text-foreground"
            />
          </div>
        </div>

        <label className="flex items-start gap-2 p-3 rounded-md border border-emerald-500/30 bg-emerald-500/5 cursor-pointer">
          <input
            type="checkbox"
            data-testid="rights-confirm-checkbox"
            checked={confirmed}
            onChange={(e) => setConfirmed(e.target.checked)}
            className="mt-0.5 accent-emerald-500"
          />
          <span className="text-[11px] text-foreground">
            <strong>I confirm I hold the necessary rights or permission to publish this clip</strong>, and I understand
            that disclaimers provide informational attribution only and do not override YouTube/Instagram copyright
            enforcement.
          </span>
        </label>

        {review?.reason && (
          <p className="text-[11px] text-muted-foreground flex items-center gap-1.5" data-testid="rights-reason-text">
            <FileCheck2 className="h-3.5 w-3.5 shrink-0 text-primary" />
            <span>{review.reason}</span>
          </p>
        )}

        {statusMsg && (
          <p className="text-[11px] text-emerald-400 flex items-center gap-1" data-testid="rights-saved-msg">
            <CheckCircle2 className="h-3.5 w-3.5" />
            <span>{statusMsg}</span>
          </p>
        )}
        {errorMsg && <p className="text-[11px] text-destructive">{errorMsg}</p>}

        <div className="flex justify-end">
          <Button
            type="button"
            size="sm"
            onClick={handleSave}
            disabled={saving}
            data-testid="rights-save-button"
            className="h-8 text-xs"
          >
            {saving ? "Saving Checklist..." : "Save Content Rights Decision"}
          </Button>
        </div>
      </CardContent>
    </Card>
  );
};
