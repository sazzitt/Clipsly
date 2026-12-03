import React, { useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ExternalLink,
  KeyRound,
  Link2,
  RefreshCw,
  ShieldAlert,
  Trash2,
  Youtube,
  Instagram,
} from "lucide-react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Badge } from "../../../components/ui/badge";
import { Button } from "../../../components/ui/button";
import { api, ClipslyApiError } from "../../../services/api";
import type { PublishingConfig, SocialAccount } from "../../../types/api";

export const SocialSettingsSection: React.FC = () => {
  const [config, setConfig] = useState<PublishingConfig | null>(null);
  const [accounts, setAccounts] = useState<SocialAccount[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [saving, setSaving] = useState<boolean>(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // Editable form state
  const [autoPublishEnabled, setAutoPublishEnabled] = useState<boolean>(false);
  const [youtubeEnabled, setYoutubeEnabled] = useState<boolean>(true);
  const [instagramEnabled, setInstagramEnabled] = useState<boolean>(true);
  const [defaultPrivacy, setDefaultPrivacy] = useState<"private" | "unlisted" | "public">("private");
  const [madeForKids, setMadeForKids] = useState<boolean>(false);
  const [descriptionTemplate, setDescriptionTemplate] = useState<string>("");
  const [mandatoryDisclaimer, setMandatoryDisclaimer] = useState<string>("");
  const [disclaimerRequired, setDisclaimerRequired] = useState<boolean>(true);

  // Optional OAuth App Credentials entry (secrets remain blank until updated; never returned plaintext)
  const [ytClientId, setYtClientId] = useState<string>("");
  const [ytClientSecret, setYtClientSecret] = useState<string>("");
  const [igClientId, setIgClientId] = useState<string>("");
  const [igClientSecret, setIgClientSecret] = useState<string>("");

  const loadData = async (signal?: AbortSignal) => {
    try {
      setLoading(true);
      const [cfgRes, accRes] = await Promise.all([
        api.publishing.getConfig(signal),
        api.publishing.getAccounts(signal),
      ]);
      setConfig(cfgRes);
      setAutoPublishEnabled(cfgRes.auto_publish_enabled);
      setYoutubeEnabled(cfgRes.youtube_enabled);
      setInstagramEnabled(cfgRes.instagram_enabled);
      setDefaultPrivacy(cfgRes.default_privacy);
      setMadeForKids(cfgRes.made_for_kids);
      setDescriptionTemplate(cfgRes.channel_description_template || "");
      setMandatoryDisclaimer(cfgRes.mandatory_disclaimer || "");
      setDisclaimerRequired(cfgRes.disclaimer_required);
      setYtClientId(cfgRes.youtube_client_id || "");
      setIgClientId(cfgRes.instagram_client_id || "");
      setAccounts(accRes.accounts || []);
    } catch {
      // Non-fatal in isolated tests
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    const controller = new AbortController();
    loadData(controller.signal);

    const handleOAuthPopupMessage = (ev: MessageEvent) => {
      if (ev?.data?.type === "CLIPSLY_OAUTH_COMPLETE") {
        loadData();
        setStatusMsg(`${String(ev.data.platform || "Account").toUpperCase()} connected via OAuth 2.0.`);
      }
    };
    window.addEventListener("message", handleOAuthPopupMessage);
    return () => {
      controller.abort();
      window.removeEventListener("message", handleOAuthPopupMessage);
    };
  }, []);

  const handleSaveConfig = async () => {
    try {
      setSaving(true);
      setErrorMsg(null);
      setStatusMsg(null);
      const payload: Record<string, unknown> = {
        auto_publish_enabled: autoPublishEnabled,
        youtube_enabled: youtubeEnabled,
        instagram_enabled: instagramEnabled,
        default_privacy: defaultPrivacy,
        made_for_kids: madeForKids,
        channel_description_template: descriptionTemplate,
        mandatory_disclaimer: mandatoryDisclaimer,
        disclaimer_required: disclaimerRequired,
        youtube_client_id: ytClientId,
        instagram_client_id: igClientId,
      };
      if (ytClientSecret.trim()) payload.youtube_client_secret = ytClientSecret.trim();
      if (igClientSecret.trim()) payload.instagram_client_secret = igClientSecret.trim();

      const updated = await api.publishing.updateConfig(payload);
      setConfig(updated);
      setYtClientSecret("");
      setIgClientSecret("");
      setStatusMsg("Publishing, disclaimer, and OAuth preferences saved securely.");
    } catch (err: unknown) {
      setErrorMsg(err instanceof ClipslyApiError ? err.detail : "Failed updating publishing preferences.");
    } finally {
      setSaving(false);
    }
  };

  const handleConnectOAuth = async (platform: "youtube" | "instagram") => {
    try {
      setErrorMsg(null);
      const res = await api.publishing.startOAuth(platform, window.location.origin);
      window.open(res.auth_url, `clipsly_oauth_${platform}`, "width=620,height=720");
      setStatusMsg(`Opened official ${platform} OAuth authorization window.`);
    } catch (err: unknown) {
      setErrorMsg(
        err instanceof ClipslyApiError
          ? err.detail
          : `Unable to start ${platform} OAuth flow. Verify OAuth Client ID and Secret.`
      );
    }
  };

  const handleDisconnect = async (accountId: string) => {
    try {
      await api.publishing.disconnectAccount(accountId);
      await loadData();
      setStatusMsg("Account disconnected and local encrypted tokens cleared.");
    } catch (err: unknown) {
      setErrorMsg(err instanceof ClipslyApiError ? err.detail : "Disconnect failed.");
    }
  };

  const handleUpdateAccountConsent = async (acc: SocialAccount, consent: boolean, baseUrl?: string) => {
    try {
      setErrorMsg(null);
      await api.publishing.updateAccount(acc.id, {
        temp_media_host_consent: consent,
        temp_media_base_url: baseUrl ?? acc.temp_media_base_url ?? undefined,
      });
      await loadData();
      setStatusMsg("Instagram temporary HTTPS media settings saved.");
    } catch (err: unknown) {
      setErrorMsg(err instanceof ClipslyApiError ? err.detail : "Failed updating account consent.");
    }
  };

  const handleSelectAccount = async (accId: string) => {
    try {
      await api.publishing.updateAccount(accId, { is_selected: true });
      await loadData();
    } catch (err: unknown) {
      setErrorMsg(err instanceof ClipslyApiError ? err.detail : "Failed switching active account.");
    }
  };

  const ytAccounts = accounts.filter((a) => a.platform === "youtube");
  const igAccounts = accounts.filter((a) => a.platform === "instagram");

  return (
    <div className="space-y-4" data-testid="settings-publishing-section">
      {/* 1. Social Accounts & OAuth Credentials */}
      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <CardTitle className="text-sm flex items-center gap-2">
                <Link2 className="h-4 w-4 text-primary" />
                Social Accounts (Official OAuth 2.0)
              </CardTitle>
              <CardDescription>
                Connect YouTube channels and Instagram Professional accounts using OAuth. Passwords are never stored;
                refresh tokens are encrypted at rest locally.
              </CardDescription>
            </div>
            <Button variant="ghost" size="sm" onClick={() => loadData()} disabled={loading} className="h-8 text-xs">
              <RefreshCw className={`h-3.5 w-3.5 mr-1.5 ${loading ? "animate-spin" : ""}`} />
              Refresh
            </Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-4 text-xs">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {/* YouTube Card */}
            <div className="p-3.5 rounded-lg border border-border/70 bg-secondary/20 space-y-3" data-testid="social-card-youtube">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2 font-semibold text-foreground">
                  <Youtube className="h-4 w-4 text-red-400" />
                  <span>YouTube (Data API v3)</span>
                </div>
                <Badge variant="outline" className="text-[10px]">
                  {config?.has_youtube_credentials ? "OAuth Configured" : "Needs OAuth Keys"}
                </Badge>
              </div>

              {ytAccounts.length === 0 ? (
                <p className="text-[11px] text-muted-foreground">No YouTube channel connected yet.</p>
              ) : (
                <div className="space-y-2">
                  {ytAccounts.map((acc) => (
                    <div key={acc.id} className="p-2.5 rounded border border-border/60 bg-background/70 flex items-center justify-between gap-2">
                      <div className="min-w-0">
                        <p className="font-medium text-foreground truncate">{acc.account_name}</p>
                        <p className="text-[11px] text-muted-foreground font-mono">
                          {acc.handle || acc.external_account_id} · {acc.status}
                        </p>
                      </div>
                      <div className="flex items-center gap-1.5 shrink-0">
                        {!acc.is_selected && acc.status === "CONNECTED" && (
                          <Button size="sm" variant="outline" onClick={() => handleSelectAccount(acc.id)} className="h-7 text-[11px]">
                            Select
                          </Button>
                        )}
                        {acc.is_selected && (
                          <Badge className="text-[10px] bg-emerald-500/20 text-emerald-300 border-emerald-500/40">Active</Badge>
                        )}
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() => handleDisconnect(acc.id)}
                          title="Disconnect account"
                          className="h-7 w-7 p-0 text-muted-foreground hover:text-destructive"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </Button>
                      </div>
                    </div>
                  ))}
                </div>
              )}

              <div className="space-y-1.5 pt-1 border-t border-border/40">
                <label className="text-[11px] text-muted-foreground flex items-center gap-1">
                  <KeyRound className="h-3 w-3" /> Google OAuth Client ID &amp; Secret
                </label>
                <input
                  type="text"
                  data-testid="yt-client-id-input"
                  value={ytClientId}
                  onChange={(e) => setYtClientId(e.target.value)}
                  placeholder="Google OAuth Client ID"
                  className="w-full h-8 rounded border border-border bg-background px-2 text-xs font-mono"
                />
                <input
                  type="password"
                  data-testid="yt-client-secret-input"
                  value={ytClientSecret}
                  onChange={(e) => setYtClientSecret(e.target.value)}
                  placeholder={config?.has_youtube_credentials ? "Client Secret saved (enter to replace)" : "Google OAuth Client Secret"}
                  className="w-full h-8 rounded border border-border bg-background px-2 text-xs font-mono"
                />
              </div>

              <Button
                type="button"
                size="sm"
                onClick={() => handleConnectOAuth("youtube")}
                data-testid="connect-youtube-oauth-btn"
                className="w-full h-8 text-xs gap-1.5"
              >
                <ExternalLink className="h-3.5 w-3.5" />
                Connect / Re-authenticate YouTube
              </Button>
            </div>

            {/* Instagram Card */}
            <div className="p-3.5 rounded-lg border border-border/70 bg-secondary/20 space-y-3" data-testid="social-card-instagram">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2 font-semibold text-foreground">
                  <Instagram className="h-4 w-4 text-pink-400" />
                  <span>Instagram (Graph Reels API)</span>
                </div>
                <Badge variant="outline" className="text-[10px]">
                  Professional Required
                </Badge>
              </div>

              <div className="p-2 rounded border border-amber-500/30 bg-amber-500/5 text-[11px] text-amber-200/90">
                {config?.instagram_api_notice ||
                  "Requires an Instagram Professional (Creator/Business) account and explicit temporary HTTPS URL consent. Manual export fallback is always available."}
              </div>

              {igAccounts.length === 0 ? (
                <p className="text-[11px] text-muted-foreground">No Instagram Professional account connected yet.</p>
              ) : (
                <div className="space-y-2">
                  {igAccounts.map((acc) => (
                    <div key={acc.id} className="p-2.5 rounded border border-border/60 bg-background/70 space-y-2">
                      <div className="flex items-center justify-between gap-2">
                        <div className="min-w-0">
                          <p className="font-medium text-foreground truncate">{acc.account_name}</p>
                          <p className="text-[11px] text-muted-foreground font-mono">
                            {acc.handle || acc.external_account_id} · {acc.account_type} · {acc.status}
                          </p>
                        </div>
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() => handleDisconnect(acc.id)}
                          className="h-7 w-7 p-0 text-muted-foreground hover:text-destructive"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </Button>
                      </div>
                      <label className="flex items-start gap-2 text-[11px] cursor-pointer">
                        <input
                          type="checkbox"
                          checked={acc.temp_media_host_consent}
                          onChange={(e) => handleUpdateAccountConsent(acc, e.target.checked)}
                          className="mt-0.5 accent-primary"
                        />
                        <span className="text-muted-foreground">
                          Consent to temporary expiring media serving URL while Instagram pulls Reel MP4
                        </span>
                      </label>
                      <input
                        type="url"
                        defaultValue={acc.temp_media_base_url || ""}
                        placeholder="https://your-https-tunnel.example.com"
                        onBlur={(e) => {
                          if (e.target.value !== (acc.temp_media_base_url || "")) {
                            handleUpdateAccountConsent(acc, acc.temp_media_host_consent, e.target.value);
                          }
                        }}
                        className="w-full h-7 rounded border border-border bg-background px-2 text-[11px] font-mono"
                      />
                    </div>
                  ))}
                </div>
              )}

              <div className="space-y-1.5 pt-1 border-t border-border/40">
                <label className="text-[11px] text-muted-foreground flex items-center gap-1">
                  <KeyRound className="h-3 w-3" /> Meta / Instagram App ID &amp; Secret
                </label>
                <input
                  type="text"
                  data-testid="ig-client-id-input"
                  value={igClientId}
                  onChange={(e) => setIgClientId(e.target.value)}
                  placeholder="Meta App ID"
                  className="w-full h-8 rounded border border-border bg-background px-2 text-xs font-mono"
                />
                <input
                  type="password"
                  data-testid="ig-client-secret-input"
                  value={igClientSecret}
                  onChange={(e) => setIgClientSecret(e.target.value)}
                  placeholder={config?.has_instagram_credentials ? "App Secret saved (enter to replace)" : "Meta App Secret"}
                  className="w-full h-8 rounded border border-border bg-background px-2 text-xs font-mono"
                />
              </div>

              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => handleConnectOAuth("instagram")}
                data-testid="connect-instagram-oauth-btn"
                className="w-full h-8 text-xs gap-1.5"
              >
                <ExternalLink className="h-3.5 w-3.5" />
                Connect Instagram Professional Account
              </Button>
            </div>
          </div>
        </CardContent>
      </Card>

      {/* 2. Auto Publishing & Default Privacy */}
      <Card>
        <CardHeader>
          <CardTitle className="text-sm">Auto Publishing &amp; Scheduler Preferences</CardTitle>
          <CardDescription>
            Control whether AI Auto Clips prepare burned MP4 exports and upload to connected platforms automatically
            after passing the Content Rights Checklist.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3 text-xs">
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <label className="flex items-center gap-2.5 p-3 rounded-lg border border-border/60 bg-secondary/30 cursor-pointer">
              <input
                type="checkbox"
                data-testid="settings-auto-publish-toggle"
                checked={autoPublishEnabled}
                onChange={(e) => setAutoPublishEnabled(e.target.checked)}
                className="accent-primary"
              />
              <span>
                <strong className="block text-foreground">Automatic Publishing</strong>
                <span className="text-[11px] text-muted-foreground">Default OFF for safety</span>
              </span>
            </label>

            <label className="flex items-center gap-2.5 p-3 rounded-lg border border-border/60 bg-secondary/30 cursor-pointer">
              <input
                type="checkbox"
                data-testid="settings-youtube-enabled-toggle"
                checked={youtubeEnabled}
                onChange={(e) => setYoutubeEnabled(e.target.checked)}
                className="accent-primary"
              />
              <span>
                <strong className="block text-foreground">YouTube Target Enabled</strong>
                <span className="text-[11px] text-muted-foreground">YouTube Shorts uploads</span>
              </span>
            </label>

            <label className="flex items-center gap-2.5 p-3 rounded-lg border border-border/60 bg-secondary/30 cursor-pointer">
              <input
                type="checkbox"
                data-testid="settings-instagram-enabled-toggle"
                checked={instagramEnabled}
                onChange={(e) => setInstagramEnabled(e.target.checked)}
                className="accent-primary"
              />
              <span>
                <strong className="block text-foreground">Instagram Target Enabled</strong>
                <span className="text-[11px] text-muted-foreground">Professional Reels API</span>
              </span>
            </label>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3 pt-1">
            <div className="space-y-1">
              <label htmlFor="settings-default-privacy" className="font-medium text-foreground block">
                Default YouTube Privacy
              </label>
              <select
                id="settings-default-privacy"
                data-testid="settings-default-privacy-select"
                value={defaultPrivacy}
                onChange={(e) => setDefaultPrivacy(e.target.value as "private" | "unlisted" | "public")}
                className="w-full h-9 rounded-md border border-border bg-background px-2.5 text-xs text-foreground"
              >
                <option value="private">Private (Recommended for Review)</option>
                <option value="unlisted">Unlisted</option>
                <option value="public">Public</option>
              </select>
            </div>

            <label className="flex items-center gap-2.5 p-3 rounded-lg border border-border/60 bg-background/60 cursor-pointer self-end">
              <input
                type="checkbox"
                data-testid="settings-made-for-kids-checkbox"
                checked={madeForKids}
                onChange={(e) => setMadeForKids(e.target.checked)}
                className="accent-primary"
              />
              <span className="text-foreground">Mark YouTube uploads as Made for Kids</span>
            </label>
          </div>

          <div className="p-2.5 rounded border border-border/60 bg-secondary/40 text-[11px] text-muted-foreground flex items-start gap-2">
            <AlertTriangle className="h-3.5 w-3.5 text-amber-400 shrink-0 mt-0.5" />
            <span>
              {config?.local_scheduler_notice ||
                "Local Scheduler Notice: Scheduled uploads run inside the local Clipsly server and require your computer and Clipsly running at the scheduled time."}
            </span>
          </div>
        </CardContent>
      </Card>

      {/* 3. Mandatory YouTube Disclaimer & Channel Footer */}
      <Card data-testid="settings-mandatory-disclaimer-card">
        <CardHeader>
          <div className="flex items-center gap-2">
            <ShieldAlert className="h-4 w-4 text-amber-400" />
            <CardTitle className="text-sm">Mandatory YouTube Disclaimer &amp; Channel Template</CardTitle>
          </div>
          <CardDescription>
            Attached automatically to every generated YouTube description. Marked required by default so accidental
            deletion is blocked.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3 text-xs">
          <div className="p-2.5 rounded border border-amber-500/35 bg-amber-500/10 text-[11px] text-amber-200">
            {config?.disclaimer_legal_notice ||
              "Important: Disclaimers are informational only and do not grant copyright rights, establish fair use, or prevent claims or strikes."}
          </div>

          <div className="space-y-1">
            <label htmlFor="settings-channel-template" className="font-medium text-foreground block">
              Channel Description Footer Template (Optional)
            </label>
            <textarea
              id="settings-channel-template"
              data-testid="settings-channel-template-textarea"
              rows={2}
              value={descriptionTemplate}
              onChange={(e) => setDescriptionTemplate(e.target.value)}
              placeholder="Channel links, podcast handles, or standard call-to-action footer..."
              className="w-full rounded-md border border-border bg-background p-2.5 text-xs text-foreground"
            />
          </div>

          <div className="space-y-1">
            <label htmlFor="settings-mandatory-disclaimer" className="font-medium text-foreground block">
              Mandatory YouTube Disclaimer Text
            </label>
            <textarea
              id="settings-mandatory-disclaimer"
              data-testid="settings-mandatory-disclaimer-textarea"
              rows={3}
              value={mandatoryDisclaimer}
              onChange={(e) => setMandatoryDisclaimer(e.target.value)}
              className="w-full rounded-md border border-border bg-background p-2.5 text-xs text-foreground font-mono"
            />
          </div>

          <label className="flex items-center gap-2 cursor-pointer text-foreground">
            <input
              type="checkbox"
              data-testid="settings-disclaimer-required-checkbox"
              checked={disclaimerRequired}
              onChange={(e) => setDisclaimerRequired(e.target.checked)}
              className="accent-primary"
            />
            <span>Enforce non-removable mandatory disclaimer on all YouTube uploads</span>
          </label>

          {statusMsg && (
            <p className="text-[11px] text-emerald-400 flex items-center gap-1" data-testid="settings-publishing-status">
              <CheckCircle2 className="h-3.5 w-3.5" />
              <span>{statusMsg}</span>
            </p>
          )}
          {errorMsg && <p className="text-[11px] text-destructive" data-testid="settings-publishing-error">{errorMsg}</p>}

          <div className="flex justify-end">
            <Button
              type="button"
              size="sm"
              onClick={handleSaveConfig}
              disabled={saving}
              data-testid="settings-publishing-save-btn"
              className="h-8 text-xs"
            >
              {saving ? "Saving Settings..." : "Save Social & Disclaimer Settings"}
            </Button>
          </div>
        </CardContent>
      </Card>
    </div>
  );
};
