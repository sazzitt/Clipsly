import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { HardDrive, Cpu, ShieldCheck, Sparkles } from "lucide-react";
import { PageContainer } from "../../components/layout/PageContainer";
import { Card, CardHeader, CardTitle, CardDescription, CardContent } from "../../components/ui/card";
import { Button } from "../../components/ui/button";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "../../components/ui/tabs";
import { useBackendHealth } from "../../hooks/useBackendHealth";
import { api } from "../../services/api";
import { SocialSettingsSection } from "../publishing/components/SocialSettingsSection";

export const SettingsPage: React.FC = () => {
  const { health } = useBackendHealth();
  const [defaultWhisperModel, setDefaultWhisperModel] = useState<string>("base");
  const [cudaEnabled, setCudaEnabled] = useState<boolean | null>(null);
  const [defaultSubtitleLanguage, setDefaultSubtitleLanguage] = useState<string>("hinglish");
  const [savingSubtitleLang, setSavingSubtitleLang] = useState<boolean>(false);
  const [subtitleLangSavedMsg, setSubtitleLangSavedMsg] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    api.transcripts
      .getModels(controller.signal)
      .then((res) => {
        if (res?.default_model) {
          setDefaultWhisperModel(res.default_model);
        }
        if (typeof res?.cuda_available === "boolean") {
          setCudaEnabled(res.cuda_available);
        }
      })
      .catch(() => {
        // Keep safe local defaults if backend is offline or stubbed in unit tests
      });
    if (typeof api.subtitles?.getLanguages === "function") {
      api.subtitles
        .getLanguages(controller.signal)
        .then((res) => {
          if (res?.default_language) {
            setDefaultSubtitleLanguage(res.default_language);
          }
        })
        .catch(() => {});
    }
    return () => controller.abort();
  }, []);

  const handleSubtitleLanguageChange = async (nextLang: string) => {
    setDefaultSubtitleLanguage(nextLang);
    setSubtitleLangSavedMsg(null);
    if (typeof api.system?.updateSetting !== "function") return;
    setSavingSubtitleLang(true);
    try {
      await api.system.updateSetting({
        key: "subtitle.default_language",
        value: nextLang,
        category: "SUBTITLES",
        description: "Default subtitle output language (hinglish, english, hindi, auto)",
      });
      setSubtitleLangSavedMsg("Saved as workstation default.");
    } catch {
      setSubtitleLangSavedMsg("Failed to persist setting.");
    } finally {
      setSavingSubtitleLang(false);
    }
  };

  return (
    <PageContainer
      title="Application Settings"
      description="Configure hardware acceleration preferences, storage paths, and model configurations."
      action={
        <div className="flex items-center gap-2">
          <Button asChild variant="outline" size="sm" className="gap-2">
            <Link to="/design-system">
              <Sparkles className="h-3.5 w-3.5 text-primary" />
              Design System
            </Link>
          </Button>
          <Button asChild variant="outline" size="sm" className="gap-2">
            <Link to="/settings/storage">
              <HardDrive className="h-3.5 w-3.5 text-primary" />
              Storage
            </Link>
          </Button>
        </div>
      }
    >
      <Tabs defaultValue="hardware" className="space-y-6">
        <TabsList>
          <TabsTrigger value="hardware">Hardware & Acceleration</TabsTrigger>
          <TabsTrigger value="transcription">Transcription Defaults</TabsTrigger>
          <TabsTrigger value="publishing" data-testid="settings-tab-publishing">Social &amp; Publishing</TabsTrigger>
          <TabsTrigger value="security">Local Isolation</TabsTrigger>
        </TabsList>

        <TabsContent value="hardware" className="space-y-4">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <Card>
              <CardHeader>
                <div className="flex items-center gap-2">
                  <Cpu className="h-4 w-4 text-emerald-400" />
                  <CardTitle className="text-sm">NVIDIA GPU Acceleration</CardTitle>
                </div>
                <CardDescription>Target hardware configuration.</CardDescription>
              </CardHeader>
              <CardContent className="space-y-2 text-xs font-mono">
                <div className="flex justify-between border-b border-border/40 pb-1.5">
                  <span className="text-muted-foreground">GPU Model:</span>
                  <span className="text-foreground">NVIDIA RTX 3050 Laptop</span>
                </div>
                <div className="flex justify-between border-b border-border/40 pb-1.5">
                  <span className="text-muted-foreground">VRAM Total:</span>
                  <span className="text-foreground">4096 MiB GDDR6</span>
                </div>
                <div className="flex justify-between border-b border-border/40 pb-1.5">
                  <span className="text-muted-foreground">CUDA Available:</span>
                  <span className={health?.cuda_available ? "text-emerald-400" : "text-amber-400"}>
                    {health?.cuda_available ? "Yes (Active)" : "No (CPU Fallback)"}
                  </span>
                </div>
                <div className="flex justify-between border-b border-border/40 pb-1.5">
                  <span className="text-muted-foreground">FFmpeg h264_nvenc Compiled:</span>
                  <span
                    className={
                      (health?.nvenc_encoder_present ?? health?.nvenc_available)
                        ? "text-foreground"
                        : "text-amber-400"
                    }
                  >
                    {(health?.nvenc_encoder_present ?? health?.nvenc_available) ? "Yes" : "No"}
                  </span>
                </div>
                <div className="flex justify-between border-b border-border/40 pb-1.5">
                  <span className="text-muted-foreground">Runtime NVENC Init:</span>
                  <span
                    className={
                      (health?.nvenc_runtime_available ?? health?.nvenc_available)
                        ? "text-emerald-400"
                        : "text-amber-400"
                    }
                  >
                    {(health?.nvenc_runtime_available ?? health?.nvenc_available)
                      ? "Available (h264_nvenc)"
                      : "Unavailable"}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Selected Render Encoder:</span>
                  <span
                    className={
                      (health?.selected_video_encoder ||
                        ((health?.nvenc_runtime_available ?? health?.nvenc_available)
                          ? "h264_nvenc"
                          : "libx264")) === "h264_nvenc"
                        ? "text-emerald-400"
                        : "text-amber-400"
                    }
                  >
                    {(health?.selected_video_encoder ||
                      ((health?.nvenc_runtime_available ?? health?.nvenc_available)
                        ? "h264_nvenc"
                        : "libx264")) === "h264_nvenc"
                      ? "h264_nvenc (GPU)"
                      : "libx264 (CPU Fallback)"}
                  </span>
                </div>
                {health?.nvenc_fallback_reason && (
                  <p className="text-[11px] text-amber-300/90 pt-1 border-t border-border/40 leading-snug">
                    {health.nvenc_fallback_reason}
                  </p>
                )}
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <div className="flex items-center gap-2">
                  <HardDrive className="h-4 w-4 text-violet-400" />
                  <CardTitle className="text-sm">Storage Configuration</CardTitle>
                </div>
                <CardDescription>Local storage paths and quotas.</CardDescription>
              </CardHeader>
              <CardContent className="space-y-2 text-xs font-mono">
                <div className="flex justify-between border-b border-border/40 pb-1.5">
                  <span className="text-muted-foreground">Database:</span>
                  <span className="text-foreground">data/clipsly.db (WAL)</span>
                </div>
                <div className="flex justify-between border-b border-border/40 pb-1.5">
                  <span className="text-muted-foreground">Upload Buffer:</span>
                  <span className="text-foreground">storage/uploads/</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-muted-foreground">Export Target:</span>
                  <span className="text-foreground">storage/exports/</span>
                </div>
              </CardContent>
            </Card>
          </div>
        </TabsContent>

        <TabsContent value="transcription" className="space-y-4">
          <Card>
            <CardHeader>
              <CardTitle className="text-sm">Speech-to-Text Defaults</CardTitle>
              <CardDescription>Model weights and compute precision for Faster-Whisper.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-3 text-xs">
              <div className="p-3 rounded-lg bg-secondary/50 border border-border/60">
                <p className="font-semibold text-foreground" data-testid="settings-default-whisper-model">
                  Default Model: Faster-Whisper {defaultWhisperModel} ({(cudaEnabled ?? health?.cuda_available) ? "Float16 CUDA" : "Int8 CPU"})
                </p>
                <p className="text-muted-foreground mt-0.5">
                  Optimized for the 4GB VRAM ceiling with Silero VAD filtering enabled and automatic CPU fallback.
                </p>
              </div>
            </CardContent>
          </Card>

          <Card data-testid="settings-subtitle-language-card">
            <CardHeader>
              <CardTitle className="text-sm">Subtitle Language Defaults</CardTitle>
              <CardDescription>
                Default script and language output for AI Auto Clips and Studio subtitle generation.
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-3 text-xs">
              <div className="space-y-1.5 max-w-md">
                <label
                  htmlFor="settings-default-subtitle-lang"
                  className="text-xs font-medium text-foreground block"
                >
                  Default Subtitle Language Mode
                </label>
                <select
                  id="settings-default-subtitle-lang"
                  data-testid="settings-subtitle-language-select"
                  value={defaultSubtitleLanguage}
                  disabled={savingSubtitleLang}
                  onChange={(e) => handleSubtitleLanguageChange(e.target.value)}
                  className="w-full h-9 rounded-md border border-border bg-background px-2.5 text-xs text-foreground"
                >
                  <option value="hinglish">Hinglish (Roman Script) — Default</option>
                  <option value="english">English Translation</option>
                  <option value="hindi">Hindi (Devanagari)</option>
                  <option value="auto">Original / Auto Detected</option>
                </select>
                <p className="text-[11px] text-muted-foreground">
                  Hinglish keeps English words in English and transliterates Hindi speech into natural Roman script.
                  Original speech transcripts are always stored separately without alteration.
                </p>
                {subtitleLangSavedMsg && (
                  <p className="text-[11px] text-emerald-400 font-medium" data-testid="settings-subtitle-lang-status">
                    {subtitleLangSavedMsg}
                  </p>
                )}
              </div>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="publishing" className="space-y-4">
          <SocialSettingsSection />
        </TabsContent>

        <TabsContent value="security" className="space-y-4">
          <Card>
            <CardHeader>
              <div className="flex items-center gap-2">
                <ShieldCheck className="h-4 w-4 text-blue-400" />
                <CardTitle className="text-sm">Sovereign Localhost Loopback</CardTitle>
              </div>
              <CardDescription>Network and isolation policies.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-2 text-xs text-muted-foreground">
              <p>
                Clipsly runs strictly on <code className="text-foreground font-mono">127.0.0.1:8000</code>. No telemetry or external cloud egress is permitted.
              </p>
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>
    </PageContainer>
  );
};
