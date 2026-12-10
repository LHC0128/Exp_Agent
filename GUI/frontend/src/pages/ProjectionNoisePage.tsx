import { workflowPage } from "./workflowPage";

export const ProjectionNoisePage = workflowPage("projection-noise", {
  analysisParameterKeys: Object.fromEntries(["WELCH_NPERSEG", "FIT_HALF_WIDTH_HZ"].map(key => [key, key])),
});
