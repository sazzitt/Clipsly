import React, { useCallback, useEffect, useState } from "react";
import {
  Palette,
  RotateCcw,
  Save,
  Check,
  AlertTriangle,
  RefreshCw,
  Download,
  Sliders,
  Sparkles,
} from "lucide-react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Badge } from "../../../components/ui/badge";
import { Input } from "../../../components/ui/input";
import { Label } from "../../../components/ui/label";
import { Slider } from "../../../components/ui/slider";
import { Skeleton } from "../../../components/ui/skeleton";
import { api, ClipslyApiError } from "../../../services/api";
import { useToast } from "../../../hooks/useToast";
import {
  FontMetadata,
  SubtitlePreset,
  SubtitleStyleConfig,
  SubtitleStyleUpdateRequest,
} from "../../../types/api";

interface SubtitleStylingPanelProps {
  clipId: string;
  trackId?: string;
  onStyleUpdated?: (config: SubtitleStyleConfig) => void;
}

export const SubtitleStylingPanel: React.FC<SubtitleStylingPanelProps> = ({
  clipId,
  trackId,
  onStyleUpdated,
}) => {
  const { toast } = useToast();

  const [presets, setPresets] = useState<SubtitlePreset[]>([]);
  const [fonts, setFonts] = useState<FontMetadata[]>([]);
  const [activeConfig, setActiveConfig] = useState<SubtitleStyleConfig | null>(null);

  const [selectedPresetId, setSelectedPresetId] = useState<string>("KARAOKE_AMBER");
  const [fontFamily, setFontFamily] = useState<string>("Montserrat");
  const [fontSize, setFontSize] = useState<number>(84);
  const [isBold, setIsBold] = useState<boolean>(true);
  const [isItalic, setIsItalic] = useState<boolean>(false);
  const [primaryColorHex, setPrimaryColorHex] = useState<string>("#FFFFFF");
  const [secondaryColorHex, setSecondaryColorHex] = useState<string>("#FFD700");
  const [outlineColorHex, setOutlineColorHex] = useState<string>("#000000");
  const [outlineWidth, setOutlineWidth] = useState<number>(6.0);
  const [shadowDepth, setShadowDepth] = useState<number>(3.0);
  const [marginV, setMarginV] = useState<number>(380);
  const [karaokeMode, setKaraokeMode] = useState<"none" | "k" | "kf">("kf");

  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [isSaving, setIsSaving] = useState<boolean>(false);
  const [isResetting, setIsResetting] = useState<boolean>(false);
  const [isRefreshingFonts, setIsRefreshingFonts] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  // Sync state from server config
  const applyConfigToState = useCallback((cfg: SubtitleStyleConfig) => {
    setActiveConfig(cfg);
    setSelectedPresetId(cfg.preset_name);

    const s = cfg.resolved_style;
    setFontFamily(s.font_family);
    setFontSize(s.font_size);
    setIsBold(s.is_bold);
    setIsItalic(s.is_italic);
    setPrimaryColorHex(s.primary_color_hex || "#FFFFFF");
    setSecondaryColorHex(s.secondary_color_hex || "#FFD700");
    setOutlineColorHex(s.outline_color_hex || "#000000");
    setOutlineWidth(s.outline_width);
    setShadowDepth(s.shadow_depth);
    setMarginV(s.margin_v);
    setKaraokeMode(s.karaoke_mode);
  }, []);

  // Fetch presets, fonts, and active clip style
  const loadData = useCallback(async () => {
    setIsLoading(true);
    setError(null);
    try {
      const [presetsRes, fontsRes, styleRes] = await Promise.all([
        api.subtitles.getPresets(),
        api.subtitles.getFonts(),
        api.subtitles.getClipStyle(clipId),
      ]);

      setPresets(presetsRes.presets);
      setFonts(fontsRes.fonts);
      applyConfigToState(styleRes);
    } catch (err) {
      if (!(err instanceof ClipslyApiError && err.statusCode === 404 && !trackId)) {
        const msg = err instanceof ClipslyApiError ? err.detail : "Failed to load subtitle styling data.";
        setError(msg);
      }
    } finally {
      setIsLoading(false);
    }
  }, [clipId, trackId, applyConfigToState]);

  useEffect(() => {
    loadData();
  }, [loadData]);

  // When user selects a preset card, update local controls with preset defaults
  const handleSelectPreset = (preset: SubtitlePreset) => {
    setSelectedPresetId(preset.id);
    setFontFamily(preset.font_family);
    setFontSize(preset.font_size);
    setIsBold(preset.is_bold);
    setIsItalic(preset.is_italic);
    setPrimaryColorHex(preset.primary_color_hex || "#FFFFFF");
    setSecondaryColorHex(preset.secondary_color_hex || "#FFD700");
    setOutlineColorHex(preset.outline_color_hex || "#000000");
    setOutlineWidth(preset.outline_width);
    setShadowDepth(preset.shadow_depth);
    setMarginV(preset.margin_v);
    setKaraokeMode(preset.karaoke_mode);
  };

  // Refresh installed fonts list
  const handleRefreshFonts = async () => {
    setIsRefreshingFonts(true);
    try {
      const res = await api.subtitles.getFonts(true);
      setFonts(res.fonts);
      toast({
        title: "Fonts Refreshed",
        description: `Discovered ${res.total} system fonts.`,
        variant: "default",
      });
    } catch {
      toast({
        title: "Font Refresh Failed",
        description: "Could not scan local system fonts.",
        variant: "destructive",
      });
    } finally {
      setIsRefreshingFonts(false);
    }
  };

  // Save / apply custom overrides
  const handleApplyStyling = async () => {
    setIsSaving(true);
    setError(null);
    try {
      const payload: SubtitleStyleUpdateRequest = {
        preset_name: selectedPresetId,
        custom_style_overrides: {
          font_family: fontFamily,
          font_size: fontSize,
          is_bold: isBold,
          is_italic: isItalic,
          primary_color: primaryColorHex,
          secondary_color: secondaryColorHex,
          outline_color: outlineColorHex,
          outline_width: outlineWidth,
          shadow_depth: shadowDepth,
          margin_v: marginV,
          karaoke_mode: karaokeMode,
        },
        recompile: true,
      };

      const updated = await api.subtitles.updateClipStyle(clipId, payload);
      applyConfigToState(updated);
      onStyleUpdated?.(updated);

      toast({
        title: "Styling Applied",
        description: `Active preset: ${updated.preset_name}. ASS subtitle document recompiled.`,
        variant: "default",
      });
    } catch (err) {
      const msg = err instanceof ClipslyApiError ? err.detail : "Failed to apply subtitle styling.";
      setError(msg);
      toast({
        title: "Styling Update Failed",
        description: msg,
        variant: "destructive",
      });
    } finally {
      setIsSaving(false);
    }
  };

  // Reset custom overrides to preset defaults
  const handleResetStyle = async () => {
    setIsResetting(true);
    setError(null);
    try {
      const resetConfig = await api.subtitles.resetClipStyle(clipId);
      applyConfigToState(resetConfig);
      onStyleUpdated?.(resetConfig);

      toast({
        title: "Styling Reset",
        description: `Reset to ${resetConfig.preset_name} preset defaults.`,
        variant: "default",
      });
    } catch (err) {
      const msg = err instanceof ClipslyApiError ? err.detail : "Failed to reset styling.";
      setError(msg);
      toast({
        title: "Reset Failed",
        description: msg,
        variant: "destructive",
      });
    } finally {
      setIsResetting(false);
    }
  };

  if (isLoading) {
    return (
      <Card data-testid="subtitle-styling-loading">
        <CardHeader>
          <Skeleton className="h-6 w-48 mb-2" />
          <Skeleton className="h-4 w-72" />
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
            {[1, 2, 3, 4, 5, 6].map((i) => (
              <Skeleton key={i} className="h-28 rounded-lg" />
            ))}
          </div>
          <Skeleton className="h-10 w-full" />
        </CardContent>
      </Card>
    );
  }

  const isFontFallbackActive = activeConfig?.is_font_fallback;
  const resolvedFontName = activeConfig?.resolved_font || fontFamily;
  const hasCustomOverrides = Boolean(
    activeConfig?.custom_style_overrides &&
      Object.keys(activeConfig.custom_style_overrides).length > 0
  );

  return (
    <Card data-testid="subtitle-styling-panel" className="border-border">
      <CardHeader className="pb-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Palette className="w-5 h-5 text-primary" />
            <CardTitle className="text-base font-semibold">Subtitle Styling & Presets</CardTitle>
          </div>
          <div className="flex items-center gap-2">
            <Badge variant="outline" data-testid="active-preset-badge">
              {activeConfig?.preset_name || "KARAOKE_AMBER"}
            </Badge>
            {hasCustomOverrides && (
              <Badge variant="secondary" className="text-xs" data-testid="custom-overrides-badge">
                Custom Overrides Active
              </Badge>
            )}
          </div>
        </div>
        <CardDescription className="text-xs">
          Select a professionally designed subtitle preset or fine-tune font, colors, and margins.
        </CardDescription>
      </CardHeader>

      <CardContent className="space-y-6">
        {error && (
          <div
            className="flex items-start gap-2 p-3 text-xs rounded-md bg-destructive/10 text-destructive border border-destructive/20"
            data-testid="styling-error-alert"
          >
            <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {/* 1. Six Built-in Preset Cards */}
        <div>
          <div className="flex items-center justify-between mb-2">
            <Label className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
              Style Presets
            </Label>
            <span className="text-xs text-muted-foreground">{presets.length} Presets Available</span>
          </div>

          <div
            className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-2.5"
            data-testid="preset-grid"
          >
            {presets.map((preset) => {
              const isSelected = selectedPresetId === preset.id;
              return (
                <div
                  key={preset.id}
                  data-testid={`preset-card-${preset.id}`}
                  onClick={() => handleSelectPreset(preset)}
                  className={`relative p-3 rounded-lg border text-left cursor-pointer transition-all ${
                    isSelected
                      ? "border-primary bg-primary/10 shadow-sm"
                      : "border-border hover:border-border/80 bg-card hover:bg-accent/40"
                  }`}
                >
                  <div className="flex items-start justify-between mb-1.5">
                    <span className="font-semibold text-sm text-foreground">{preset.name}</span>
                    {isSelected && (
                      <span className="flex items-center justify-center w-4 h-4 rounded-full bg-primary text-primary-foreground">
                        <Check className="w-3 h-3" />
                      </span>
                    )}
                  </div>

                  <p className="text-xs text-muted-foreground line-clamp-2 mb-2 leading-relaxed">
                    {preset.description}
                  </p>

                  <div className="flex items-center justify-between text-[11px] text-muted-foreground">
                    <span className="font-mono">{preset.font_family}</span>
                    <Badge variant="outline" className="text-[10px] px-1 py-0 h-4">
                      {preset.karaoke_mode === "kf"
                        ? "Sweep"
                        : preset.karaoke_mode === "k"
                        ? "Instant"
                        : "Static"}
                    </Badge>
                  </div>
                </div>
              );
            })}
          </div>
        </div>

        {/* 2. Detailed Controls: Typography, Colors, Layout */}
        <div className="pt-2 border-t border-border space-y-4">
          <div className="flex items-center gap-1.5 text-xs font-medium uppercase tracking-wider text-muted-foreground">
            <Sliders className="w-3.5 h-3.5" />
            <span>Customize Parameters</span>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {/* Font Family & Fallback */}
            <div className="space-y-1.5">
              <div className="flex items-center justify-between">
                <Label htmlFor="font-family" className="text-xs">
                  Font Family
                </Label>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={handleRefreshFonts}
                  disabled={isRefreshingFonts}
                  className="h-6 px-1.5 text-[11px] text-muted-foreground hover:text-foreground"
                  title="Rescan installed Windows fonts"
                >
                  <RefreshCw className={`w-3 h-3 mr-1 ${isRefreshingFonts ? "animate-spin" : ""}`} />
                  Refresh Fonts
                </Button>
              </div>

              <select
                id="font-family"
                data-testid="font-family-select"
                value={fontFamily}
                onChange={(e) => setFontFamily(e.target.value)}
                className="w-full text-xs h-9 px-2.5 rounded-md border border-input bg-background focus:outline-none focus:ring-1 focus:ring-ring"
              >
                <optgroup label="Curated Subtitle Fonts">
                  {fonts
                    .filter((f) => f.category === "curated")
                    .map((f) => (
                      <option key={`curated-${f.family}`} value={f.family}>
                        {f.family} {!f.is_available ? "(Fallback)" : ""}
                      </option>
                    ))}
                </optgroup>
                <optgroup label="System Fonts">
                  {fonts
                    .filter((f) => f.category !== "curated")
                    .map((f) => (
                      <option key={`sys-${f.family}`} value={f.family}>
                        {f.family}
                      </option>
                    ))}
                </optgroup>
              </select>

              {isFontFallbackActive && (
                <div
                  className="flex items-center gap-1.5 text-[11px] text-amber-500 bg-amber-500/10 px-2 py-1 rounded"
                  data-testid="font-fallback-warning"
                >
                  <AlertTriangle className="w-3 h-3 shrink-0" />
                  <span>
                    Font not installed. Rendering with <strong>{resolvedFontName}</strong>.
                  </span>
                </div>
              )}
            </div>

            {/* Font Size */}
            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-xs">
                <Label htmlFor="font-size">Font Size (px)</Label>
                <span className="font-mono text-muted-foreground">{fontSize} px</span>
              </div>
              <div className="flex items-center gap-3">
                <Slider
                  id="font-size"
                  data-testid="font-size-slider"
                  min={16}
                  max={160}
                  step={2}
                  value={fontSize}
                  onChange={(val: number) => setFontSize(val)}
                  className="flex-1"
                />
                <Input
                  type="number"
                  min={16}
                  max={160}
                  value={fontSize}
                  onChange={(e) => setFontSize(Number(e.target.value))}
                  className="w-16 h-8 text-xs font-mono text-center"
                />
              </div>
            </div>

            {/* Primary & Accent Colors */}
            <div className="space-y-1.5">
              <Label className="text-xs">Primary Text Color</Label>
              <div className="flex items-center gap-2">
                <input
                  type="color"
                  value={primaryColorHex.slice(0, 7)}
                  onChange={(e) => setPrimaryColorHex(e.target.value.toUpperCase())}
                  className="w-8 h-8 rounded border border-border cursor-pointer bg-transparent"
                />
                <Input
                  data-testid="primary-color-input"
                  value={primaryColorHex}
                  onChange={(e) => setPrimaryColorHex(e.target.value)}
                  className="h-8 text-xs font-mono"
                  placeholder="#FFFFFF"
                />
              </div>
            </div>

            <div className="space-y-1.5">
              <Label className="text-xs">Active Karaoke Accent Color</Label>
              <div className="flex items-center gap-2">
                <input
                  type="color"
                  value={secondaryColorHex.slice(0, 7)}
                  onChange={(e) => setSecondaryColorHex(e.target.value.toUpperCase())}
                  className="w-8 h-8 rounded border border-border cursor-pointer bg-transparent"
                />
                <Input
                  data-testid="secondary-color-input"
                  value={secondaryColorHex}
                  onChange={(e) => setSecondaryColorHex(e.target.value)}
                  className="h-8 text-xs font-mono"
                  placeholder="#FFD700"
                />
              </div>
            </div>

            {/* Outline Width & Shadow Depth */}
            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-xs">
                <Label htmlFor="outline-width">Outline Stroke Width</Label>
                <span className="font-mono text-muted-foreground">{outlineWidth.toFixed(1)} px</span>
              </div>
              <Slider
                id="outline-width"
                data-testid="outline-width-slider"
                min={0}
                max={15}
                step={0.5}
                value={outlineWidth}
                onChange={(val: number) => setOutlineWidth(val)}
              />
            </div>

            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-xs">
                <Label htmlFor="shadow-depth">Drop Shadow Depth</Label>
                <span className="font-mono text-muted-foreground">{shadowDepth.toFixed(1)} px</span>
              </div>
              <Slider
                id="shadow-depth"
                data-testid="shadow-depth-slider"
                min={0}
                max={15}
                step={0.5}
                value={shadowDepth}
                onChange={(val: number) => setShadowDepth(val)}
              />
            </div>

            {/* Vertical Margin */}
            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-xs">
                <Label htmlFor="margin-v">Vertical Position (from bottom)</Label>
                <span className="font-mono text-muted-foreground">{marginV} px</span>
              </div>
              <Slider
                id="margin-v"
                data-testid="margin-v-slider"
                min={0}
                max={800}
                step={10}
                value={marginV}
                onChange={(val: number) => setMarginV(val)}
              />
            </div>

            {/* Karaoke Mode */}
            <div className="space-y-1.5">
              <Label className="text-xs">Karaoke Animation Mode</Label>
              <div className="grid grid-cols-3 gap-1.5" data-testid="karaoke-mode-selector">
                <Button
                  type="button"
                  variant={karaokeMode === "kf" ? "default" : "outline"}
                  size="sm"
                  onClick={() => setKaraokeMode("kf")}
                  className="h-8 text-xs"
                >
                  <Sparkles className="w-3 h-3 mr-1" />
                  Sweep (\kf)
                </Button>
                <Button
                  type="button"
                  variant={karaokeMode === "k" ? "default" : "outline"}
                  size="sm"
                  onClick={() => setKaraokeMode("k")}
                  className="h-8 text-xs"
                >
                  Instant (\k)
                </Button>
                <Button
                  type="button"
                  variant={karaokeMode === "none" ? "default" : "outline"}
                  size="sm"
                  onClick={() => setKaraokeMode("none")}
                  className="h-8 text-xs"
                >
                  None (Static)
                </Button>
              </div>
            </div>
          </div>
        </div>

        {/* 3. Action Bar */}
        <div className="flex flex-wrap items-center justify-between gap-2 pt-4 border-t border-border">
          <div className="flex items-center gap-2">
            <Button
              onClick={handleApplyStyling}
              disabled={isSaving}
              data-testid="apply-style-button"
              size="sm"
              className="gap-1.5"
            >
              <Save className="w-4 h-4" />
              {isSaving ? "Applying..." : "Apply & Save Styling"}
            </Button>

            <Button
              variant="outline"
              onClick={handleResetStyle}
              disabled={isResetting}
              data-testid="reset-style-button"
              size="sm"
              className="gap-1.5 text-xs text-muted-foreground hover:text-foreground"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              {isResetting ? "Resetting..." : "Reset to Defaults"}
            </Button>
          </div>

          <a
            href={api.subtitles.getAssUrl(clipId)}
            download={`${clipId}.ass`}
            className="inline-flex items-center gap-1.5 text-xs text-muted-foreground hover:text-foreground underline underline-offset-4"
            data-testid="download-ass-link"
          >
            <Download className="w-3.5 h-3.5" />
            Download .ASS Document
          </a>
        </div>
      </CardContent>
    </Card>
  );
};
