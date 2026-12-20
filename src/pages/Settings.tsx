import { useEffect, useState } from "react";
import { motion } from "framer-motion";
import { Gauge, Palette, Save, Settings as SettingsIcon, Shield, User } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { SectionCard } from "@/components/shared/SectionCard";
import { ZoneManagerPanel } from "@/components/zones/ZoneManagerPanel";
import { RuleManagerPanel } from "@/components/rules/RuleManagerPanel";
import { AuditLogPanel } from "@/components/settings/AuditLogPanel";
import { useToast } from "@/hooks/use-toast";
import { useTheme } from "@/providers/ThemeProvider";
import { useAuth } from "@/providers/AuthProvider";
import { roleLabel } from "@/lib/auth";
import { isDemoMode } from "@/lib/demo/demo-mode";
import { ApiError, getSettings, updateSettings } from "@/lib/api-client";

export default function Settings() {
  const { toast } = useToast();
  const { theme, setTheme } = useTheme();
  const { user } = useAuth();
  const canEdit = user?.role === "admin" || user?.role === "safety_lead";
  const demo = isDemoMode();

  const [confidence, setConfidence] = useState(50);
  const [iou, setIou] = useState(45);
  const [trackingAge, setTrackingAge] = useState(30);
  const [loaded, setLoaded] = useState(false);
  const [saving, setSaving] = useState(false);

  // Hydrate from the values the pipeline is currently using.
  useEffect(() => {
    let cancelled = false;
    getSettings()
      .then((s) => {
        if (cancelled) return;
        setConfidence(Math.round(s.detection.confidence_threshold * 100));
        setIou(Math.round(s.detection.iou_threshold * 100));
        setTrackingAge(s.detection.max_tracking_age);
        setLoaded(true);
      })
      .catch(() => {
        if (!cancelled) toast({ variant: "destructive", title: "Settings unavailable", description: "Could not reach the settings service." });
      });
    return () => {
      cancelled = true;
    };
  }, [toast]);

  async function handleSave() {
    setSaving(true);
    try {
      await updateSettings({
        detection: { confidence_threshold: confidence / 100, iou_threshold: iou / 100, max_tracking_age: trackingAge },
      });
      toast({ title: "Detection settings applied", description: "Used from the next detection; tracking age applies to new sessions." });
    } catch (error) {
      const description =
        error instanceof ApiError && error.status === 403
          ? "Only administrators and safety leads can change system settings."
          : "Could not reach the settings service.";
      toast({ variant: "destructive", title: "Save failed", description });
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="flex flex-col gap-6 pb-6">
      <motion.div initial={{ opacity: 0, y: -6 }} animate={{ opacity: 1, y: 0 }}>
        <h2 className="flex items-center gap-2 font-display text-xl font-bold tracking-wide text-foreground">
          <SettingsIcon className="h-5 w-5 text-primary" />
          Settings
        </h2>
        <p className="mt-1 text-sm text-muted-foreground">Detection thresholds, zones, rules and the audit trail.</p>
      </motion.div>

      <Tabs defaultValue="detection">
        <TabsList className="flex-wrap">
          <TabsTrigger value="detection">Detection</TabsTrigger>
          <TabsTrigger value="zones">Zones</TabsTrigger>
          <TabsTrigger value="rules">Rules</TabsTrigger>
          <TabsTrigger value="audit">Audit Log</TabsTrigger>
          <TabsTrigger value="account">Account</TabsTrigger>
        </TabsList>

        <TabsContent value="detection" className="flex flex-col gap-4">
          <SectionCard
            title="Detection"
            description={
              !canEdit
                ? "Read-only: only administrators and safety leads can change these."
                : demo
                  ? "Applied to every in-browser detection from the next frame. Held in this tab's memory until reload."
                  : "Applied to every detector call from the next frame. Held in server memory: a restart returns to the deployment defaults."
            }
            icon={Gauge}
            right={
              canEdit ? (
                <Button size="sm" disabled={saving || !loaded} onClick={() => void handleSave()}>
                  <Save className="h-3.5 w-3.5" /> Save
                </Button>
              ) : undefined
            }
          >
            <SliderRow label="Confidence threshold" hint="Boxes below this detector confidence are discarded." value={confidence} onChange={setConfidence} disabled={!canEdit} suffix="%" />
            <SliderRow label="NMS IoU threshold" hint="Overlapping boxes above this IoU are merged by non-maximum suppression." value={iou} onChange={setIou} disabled={!canEdit} suffix="%" />
            <SliderRow
              label="Max tracking age (frames)"
              hint={
                demo
                  ? "Not used by the in-browser demo, which has no tracker; applies to the server pipeline."
                  : "Frames a track survives unmatched before expiring. Applies to video jobs and webcam sessions started after saving."
              }
              value={trackingAge}
              onChange={setTrackingAge}
              disabled={!canEdit}
              min={1}
              max={120}
              suffix=""
            />
          </SectionCard>

          <SectionCard title="Tracker" icon={Shield}>
            <p className="text-xs text-muted-foreground">
              Per-class IoU tracker with constant-velocity prediction and optimal (Hungarian) assignment. The design and its
              measured identity-switch rates are documented in docs/TRACKING.md.
            </p>
          </SectionCard>
        </TabsContent>

        <TabsContent value="zones" className="flex flex-col gap-4">
          <ZoneManagerPanel />
        </TabsContent>

        <TabsContent value="rules" className="flex flex-col gap-4">
          <RuleManagerPanel />
        </TabsContent>

        <TabsContent value="audit" className="flex flex-col gap-4">
          <AuditLogPanel />
        </TabsContent>

        <TabsContent value="account" className="flex flex-col gap-4">
          <SectionCard title="Account" description="Account details are managed by an administrator (Users)." icon={User}>
            <dl className="grid grid-cols-1 gap-4 text-xs sm:grid-cols-3">
              <ReadOnly label="Name" value={user ? user.full_name ?? user.username : "—"} />
              <ReadOnly label="Email" value={user?.email ?? "—"} />
              <ReadOnly label="Role" value={user ? roleLabel(user.role) : "—"} />
            </dl>
          </SectionCard>

          <SectionCard title="Appearance" description="Stored in this browser." icon={Palette}>
            <div className="flex items-center justify-between gap-4">
              <div>
                <p className="text-xs font-medium text-foreground">Dark mode</p>
                <p className="text-[11px] text-muted-foreground">Recommended for monitoring rooms.</p>
              </div>
              <Switch checked={theme === "dark"} onCheckedChange={(v) => setTheme(v ? "dark" : "light")} />
            </div>
          </SectionCard>
        </TabsContent>
      </Tabs>
    </div>
  );
}

function ReadOnly({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-[10px] uppercase tracking-[0.1em] text-muted-foreground">{label}</dt>
      <dd className="mt-1 text-foreground">{value}</dd>
    </div>
  );
}

function SliderRow({
  label,
  hint,
  value,
  onChange,
  disabled = false,
  min = 0,
  max = 100,
  suffix = "%",
}: {
  label: string;
  hint?: string;
  value: number;
  onChange: (v: number) => void;
  disabled?: boolean;
  min?: number;
  max?: number;
  suffix?: string;
}) {
  return (
    <div>
      <div className="mb-1.5 flex items-center justify-between">
        <span className="text-xs font-medium text-foreground">{label}</span>
        <span className="font-mono text-xs text-muted-foreground">
          {value}
          {suffix}
        </span>
      </div>
      {hint && <p className="mb-2 text-[11px] text-muted-foreground">{hint}</p>}
      <Slider aria-label={label} min={min} max={max} step={1} value={[value]} disabled={disabled} onValueChange={([v]) => onChange(v)} />
    </div>
  );
}
