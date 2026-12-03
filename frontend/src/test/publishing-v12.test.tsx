import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { BackendHealthProvider } from "../components/providers/BackendHealthProvider";
import { SettingsPage } from "../features/settings/SettingsPage";
import { PublishingPage } from "../features/publishing/PublishingPage";
import { api } from "../services/api";

const mockConfig = {
  auto_publish_enabled: false,
  youtube_enabled: true,
  instagram_enabled: true,
  default_privacy: "private" as const,
  made_for_kids: false,
  channel_description_template: "Subscribe for more AI coding shorts!",
  mandatory_disclaimer: "Mandatory Disclaimer: Informational commentary notice only.",
  disclaimer_required: true,
  youtube_client_id: "yt-cid-1",
  has_youtube_credentials: true,
  instagram_client_id: "ig-cid-1",
  has_instagram_credentials: false,
  local_scheduler_notice: "Local scheduler requires Clipsly running at scheduled time.",
  disclaimer_legal_notice: "Disclaimers do not prevent copyright claims or establish fair use.",
  instagram_api_notice: "Instagram API requires Professional (Creator/Business) account.",
};

describe("Clipsly v1.2 Social Settings & Publishing UI", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(api.system, "getHealth").mockResolvedValue({
      status: "healthy",
      version: "1.0.0",
      database_connected: true,
      cuda_available: true,
      nvenc_available: true,
      nvenc_encoder_present: true,
      nvenc_runtime_available: true,
      selected_video_encoder: "h264_nvenc",
      active_jobs_count: 0,
      uptime_seconds: 12,
    });
    vi.spyOn(api.transcripts, "getModels").mockResolvedValue({
      models: [],
      default_model: "base",
      cuda_available: true,
      cuda_compute_types: ["float16"],
      cpu_compute_types: ["int8"],
    });
    vi.spyOn(api.subtitles, "getLanguages").mockResolvedValue({
      default_language: "hinglish",
      languages: [{ id: "hinglish", label: "Hinglish (Roman Script)", description: "Default" }],
      total: 1,
    });
    vi.spyOn(api.publishing, "getConfig").mockResolvedValue(mockConfig);
    vi.spyOn(api.publishing, "getAccounts").mockResolvedValue({
      accounts: [
        {
          id: "acc-yt-1",
          platform: "youtube",
          account_name: "Clipsly Shorts",
          external_account_id: "UC123",
          handle: "@clipslyshorts",
          account_type: "CHANNEL",
          is_selected: true,
          auto_publish_enabled: true,
          status: "CONNECTED",
          has_refresh_token: true,
          scopes: [],
          default_privacy: "private",
          made_for_kids: false,
          default_category_id: "22",
          description_template: "",
          mandatory_disclaimer: mockConfig.mandatory_disclaimer,
          disclaimer_required: true,
          temp_media_host_consent: false,
        },
      ],
    });
    vi.spyOn(api.publishing, "updateConfig").mockImplementation(async (payload) => ({
      ...mockConfig,
      ...payload,
    }));
  });

  it("renders Social & Publishing settings tab, mandatory disclaimer, and saves preferences", async () => {
    const user = userEvent.setup();
    render(
      <BackendHealthProvider>
        <MemoryRouter initialEntries={["/settings"]}>
          <Routes>
            <Route path="/settings" element={<SettingsPage />} />
          </Routes>
        </MemoryRouter>
      </BackendHealthProvider>
    );

    const pubTab = await screen.findByTestId("settings-tab-publishing");
    await user.click(pubTab);

    const autoToggle = await screen.findByTestId("settings-auto-publish-toggle");
    expect((autoToggle as HTMLInputElement).checked).toBe(false);
    expect(screen.getByText(/Disclaimers do not prevent copyright claims/i)).toBeTruthy();
    expect(screen.getByText(/Clipsly Shorts/)).toBeTruthy();

    fireEvent.click(autoToggle);
    fireEvent.click(screen.getByTestId("settings-publishing-save-btn"));

    await waitFor(() => {
      expect(api.publishing.updateConfig).toHaveBeenCalledWith(
        expect.objectContaining({
          auto_publish_enabled: true,
          mandatory_disclaimer: mockConfig.mandatory_disclaimer,
          disclaimer_required: true,
        })
      );
    });
  });

  it("renders Publishing Workstation queue, rights checklist toggle, and manual fallback package", async () => {
    vi.spyOn(api.clips, "list").mockResolvedValue({
      total: 1,
      page: 1,
      limit: 50,
      pages: 1,
      items: [
        {
          id: "clip-1",
          video_id: "vid-1",
          title: "Hinglish AI Short",
          start_ms: 0,
          end_ms: 15000,
          duration_ms: 15000,
          aspect_ratio_mode: "BLUR_PAD",
          conversion_mode: "BLUR_PAD",
          width: 1080,
          height: 1920,
          fps: 30,
          status: "COMPLETED",
          subtitle_enabled: true,
          subtitle_style_preset: "KARAOKE_AMBER",
          created_at: new Date().toISOString(),
        },
      ],
    });

    const jobDraft = {
      id: "job-pub-1",
      clip_id: "clip-1",
      clip_title: "Hinglish AI Short",
      export_job_id: "exp-1",
      video_id: "vid-1",
      overall_status: "REVIEW_REQUIRED" as const,
      schedule_mode: "MANUAL" as const,
      rights_status_snapshot: "RIGHTS_UNKNOWN" as const,
      auto_triggered: false,
      targets: [
        {
          id: "tgt-yt-1",
          publish_job_id: "job-pub-1",
          platform: "youtube" as const,
          status: "REVIEW_REQUIRED" as const,
          progress_percent: 0,
          title: "Guys, aaj hum AI coding build karenge!",
          description: "Highlight summary\n\n---\nMandatory Disclaimer: Informational commentary notice only.",
          hashtags: ["#Shorts", "#Hinglish"],
          tags: ["Hinglish", "Shorts"],
          category_id: "28",
          privacy_status: "private",
          made_for_kids: false,
          disclaimer_text: "Mandatory Disclaimer: Informational commentary notice only.",
          disclaimer_attached: true,
          temp_media_host_consent: false,
          attempt_count: 0,
        },
        {
          id: "tgt-ig-1",
          publish_job_id: "job-pub-1",
          platform: "instagram" as const,
          status: "REVIEW_REQUIRED" as const,
          progress_percent: 0,
          caption: "Guys, aaj hum AI coding build karenge! #Hinglish #ReelsIndia",
          hashtags: ["#Hinglish", "#ReelsIndia"],
          tags: [],
          privacy_status: "private",
          made_for_kids: false,
          disclaimer_text: "",
          disclaimer_attached: false,
          temp_media_host_consent: false,
          attempt_count: 0,
        },
      ],
    };

    vi.spyOn(api.publishing, "listJobs").mockResolvedValue({ jobs: [jobDraft] });
    vi.spyOn(api.publishing, "getRights").mockResolvedValue({
      clip_id: "clip-1",
      video_id: "vid-1",
      source_ownership: "UNKNOWN",
      user_confirmed_rights: false,
      third_party_footage: false,
      third_party_music: false,
      attribution_notes: "",
      license_notes: "",
      review_status: "RIGHTS_UNKNOWN",
      reason: "Confirm rights checklist first.",
      auto_publish_permitted: false,
    });
    vi.spyOn(api.publishing, "updateRights").mockResolvedValue({
      clip_id: "clip-1",
      video_id: "vid-1",
      source_ownership: "OWN_ORIGINAL",
      user_confirmed_rights: true,
      third_party_footage: false,
      third_party_music: false,
      attribution_notes: "My own screen recording",
      license_notes: "",
      review_status: "RIGHTS_CONFIRMED",
      reason: "Confirmed",
      auto_publish_permitted: true,
    });
    vi.spyOn(api.publishing, "getManualPackage").mockResolvedValue({
      publish_job_id: "job-pub-1",
      clip_id: "clip-1",
      clip_title: "Hinglish AI Short",
      export_job_id: "exp-1",
      download_url: "/api/v1/exports/exp-1/download",
      platforms: {
        youtube: {
          title: jobDraft.targets[0].title,
          description: jobDraft.targets[0].description,
          hashtags: ["#Shorts"],
          tags: ["Hinglish"],
        },
      },
    });

    render(
      <MemoryRouter initialEntries={["/publishing"]}>
        <Routes>
          <Route path="/publishing" element={<PublishingPage />} />
        </Routes>
      </MemoryRouter>
    );

    expect(await screen.findByTestId("publish-job-card-job-pub-1")).toBeTruthy();
    expect(screen.getByText(/Disclaimer Attached/i)).toBeTruthy();

    // Open Rights Review Checklist and confirm OWN_ORIGINAL
    fireEvent.click(screen.getByTestId("review-rights-btn-job-pub-1"));
    const ownSelect = await screen.findByTestId("rights-ownership-select");
    fireEvent.change(ownSelect, { target: { value: "OWN_ORIGINAL" } });
    fireEvent.click(screen.getByTestId("rights-confirm-checkbox"));
    fireEvent.click(screen.getByTestId("rights-save-button"));

    await waitFor(() => {
      expect(api.publishing.updateRights).toHaveBeenCalledWith(
        "clip-1",
        expect.objectContaining({
          source_ownership: "OWN_ORIGINAL",
          user_confirmed_rights: true,
        })
      );
    });

    // Open Manual Copy Package
    fireEvent.click(screen.getByTestId("manual-package-btn-job-pub-1"));
    expect(await screen.findByTestId("manual-publish-package-card")).toBeTruthy();
  });
});
