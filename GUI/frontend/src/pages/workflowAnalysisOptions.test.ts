import { describe, expect, it } from "vitest";

import {
  analysisOptionsFromFlow,
  externalAnalysisOptionKey,
  type AnalysisOptionMapping,
  type WorkflowAnalysisFlow,
} from "../components/workflow/analysisOptions";
import manifestsFixture from "./workflowAnalysisManifests.fixture.json";

const manifests = manifestsFixture as unknown as Record<string, WorkflowAnalysisFlow>;

const identityKeys = (...names: string[]) => Object.fromEntries(names.map(name => [name, name]));

// 删除薄页前逐页抄录的旧映射；前缀缺省值统一记为 ANALYSIS_。
const LEGACY_THIN_PAGE_MAPPINGS: Record<string, AnalysisOptionMapping> = {
  "bb-duty-scan-burst": {
    prefix: "ANALYSIS_",
    keys: identityKeys("POST_DARK_TIME_S"),
  },
  "coil-constant-calibration": {
    prefix: "ANALYSIS_",
    keys: identityKeys("LINEAR_R_SQUARED_MIN", "GYROMAGNETIC_RATIO_HZ_PER_NT",
      "MIN_ACCEPTED_POINTS", "MIN_BRANCH_POINTS", "BRANCH_SLOPE_TOLERANCE", "NEAR_ZERO_FIT_FLOOR_HZ"),
  },
  "bperp-null": { prefix: "ANALYSIS_" },
  "coil-drive-characterization": {
    prefix: "ANALYSIS_",
    keys: identityKeys("AREA_TOLERANCE"),
  },
  "rf-phase-sensitivity-main-field-scan": { prefix: "ANALYSIS_" },
  "t1-calibration": { prefix: "" },
  "z-chain-stability": { prefix: "ANALYSIS_" },
  "xy-direct-aw-dc-calibration": { prefix: "" },
  "mx-sine-control-rf-phase-sensitivity": { prefix: "ANALYSIS_" },
  "rf-phase-response": { prefix: "ANALYSIS_" },
  "rf-sensitivity-direct-aw-frequency": { prefix: "" },
  "mx-rf-amplitude-sensitivity-scan": { prefix: "ANALYSIS_" },
  "mx-main-field-scope-noise-spectrum": {
    prefix: "ANALYSIS_",
    keys: identityKeys("WELCH_NPERSEG", "FIT_PEAK_MARGIN_HZ", "FIT_HALF_WIDTH_HZ", "FIT_GAMMA_GUESS_HZ",
      "FIT_EXAMPLE_PLOT_COUNT", "GLOBAL_2D_ANALYSIS_ENABLED", "GLOBAL_FIT_FREQUENCY_MIN_HZ",
      "GLOBAL_CORE_FIT_FREQUENCY_MIN_HZ", "GLOBAL_FIT_FREQUENCY_MAX_HZ", "GLOBAL_BACKGROUND_MARGIN_HZ",
      "GLOBAL_CV_FOLDS"),
  },
  "mx-main-field-calibration": {
    prefix: "ANALYSIS_",
    keys: identityKeys("GYROMAGNETIC_RATIO_HZ_PER_NT", "LINEAR_R_SQUARED_MIN"),
  },
  "noise-spectrum-xy-demod3-r": { prefix: "ANALYSIS_", keys: {} },
  "mx-sine-control-field-optimization": { prefix: "ANALYSIS_" },
  "mx-y-rf-sensitivity": {
    prefix: "ANALYSIS_",
    keys: identityKeys("FIT_R_SQUARED_MIN", "FIT_RELATIVE_GAMMA_UNCERTAINTY_MAX", "R_BAD_POINT_STD_THRESHOLD_V",
      "Y_RF_NT_PER_VPP", "LOW_FREQ_SKIP_HZ", "LINEAR_CHECK_GAMMA_FRACTION", "SLOPE_AGREEMENT_TOLERANCE"),
  },
  "mx-standard-rf-phase-sensitivity": { prefix: "ANALYSIS_" },
  "rf-sensitivity-constxy-frequency": { prefix: "" },
  "mx-y-rf-probe-detuning-optimization": {
    prefix: "ANALYSIS_",
    keys: identityKeys("FIT_R_SQUARED_MIN", "FIT_RELATIVE_GAMMA_UNCERTAINTY_MAX", "R_BAD_POINT_STD_THRESHOLD_V",
      "Y_RF_NT_PER_VPP", "LOW_FREQ_SKIP_HZ", "LINEAR_CHECK_GAMMA_FRACTION", "SLOPE_AGREEMENT_TOLERANCE"),
  },
  "pi-width-scan": { prefix: "ANALYSIS_" },
  "pi-pulse-calibration": { prefix: "ANALYSIS_" },
  "photon-shot-noise": {
    prefix: "ANALYSIS_",
    keys: identityKeys("PSD_NPERSEG", "FLAT_FREQ_FRACTION", "FIT_START_IDX"),
  },
  "projection-noise": {
    prefix: "ANALYSIS_",
    keys: identityKeys("WELCH_NPERSEG", "FIT_HALF_WIDTH_HZ"),
  },
  "rf-phase-sensitivity": { prefix: "ANALYSIS_" },
  "mx-y-rf-power-optimization": {
    prefix: "ANALYSIS_",
    keys: identityKeys("FIT_R_SQUARED_MIN", "FIT_RELATIVE_GAMMA_UNCERTAINTY_MAX", "R_BAD_POINT_STD_THRESHOLD_V",
      "Y_RF_NT_PER_VPP", "LOW_FREQ_SKIP_HZ", "LINEAR_CHECK_GAMMA_FRACTION", "SLOPE_AGREEMENT_TOLERANCE"),
  },
  "t2-calibration": { prefix: "" },
  "z-field-bandwidth": { prefix: "" },
  "bb-power-scan-burst": { prefix: "" },
};

const manifestParameters = (id: string) =>
  [...new Set(manifests[id].analysis.flatMap(stage => stage.parameters))];

const probeKeys = (id: string) =>
  [...new Set([...manifestParameters(id), ...Object.keys(LEGACY_THIN_PAGE_MAPPINGS[id].keys ?? {})])];

// 旧薄页沿用默认前缀 ANALYSIS_，提交的分析覆盖键带前缀，后端 resolve_options 只认清单参数名，
// 重新分析恒返回 422；自动页改用清单参数名修正这两项。
const LEGACY_BROKEN = ["mx-rf-amplitude-sensitivity-scan", "pi-width-scan"];

describe("工作流薄页分析选项映射快照", () => {
  it("清单夹具覆盖全部 29 个薄页", () => {
    expect(Object.keys(LEGACY_THIN_PAGE_MAPPINGS)).toHaveLength(29);
    expect(Object.keys(manifests).sort()).toEqual(Object.keys(LEGACY_THIN_PAGE_MAPPINGS).sort());
  });

  it.each(Object.keys(LEGACY_THIN_PAGE_MAPPINGS))("%s 自动映射的外部键等于清单参数名", id => {
    const derived = analysisOptionsFromFlow(manifests[id]);
    expect(derived.prefix).toBe("");
    for (const name of manifestParameters(id)) {
      expect(externalAnalysisOptionKey(name, derived), name).toBe(name);
    }
    if (!LEGACY_BROKEN.includes(id)) {
      const legacy = LEGACY_THIN_PAGE_MAPPINGS[id];
      for (const name of probeKeys(id)) {
        expect(externalAnalysisOptionKey(name, derived), name).toBe(externalAnalysisOptionKey(name, legacy));
      }
    }
  });

  it("只有两项旧映射与清单不符，均为旧页带前缀提交导致的缺陷", () => {
    const mismatches = Object.keys(LEGACY_THIN_PAGE_MAPPINGS).filter(id => {
      const legacy = LEGACY_THIN_PAGE_MAPPINGS[id];
      const derived = analysisOptionsFromFlow(manifests[id]);
      return probeKeys(id).some(name => externalAnalysisOptionKey(name, legacy) !== externalAnalysisOptionKey(name, derived));
    });
    expect(mismatches.sort()).toEqual(LEGACY_BROKEN);
    for (const id of LEGACY_BROKEN) {
      for (const name of manifestParameters(id)) {
        expect(externalAnalysisOptionKey(name, LEGACY_THIN_PAGE_MAPPINGS[id])).toBe(`ANALYSIS_${name}`);
      }
    }
  });
});
