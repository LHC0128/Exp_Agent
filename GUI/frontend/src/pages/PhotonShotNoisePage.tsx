import { workflowPage } from "./workflowPage";

export const PhotonShotNoisePage = workflowPage("photon-shot-noise", {
  analysisParameterKeys: {
    PSD_NPERSEG: "PSD_NPERSEG",
    FLAT_FREQ_FRACTION: "FLAT_FREQ_FRACTION",
    FIT_START_IDX: "FIT_START_IDX",
  } });
