"""双构型射频幅扫分步分析。"""
from lab_workflows.staged_workflow import StagedAnalysis

from . import analysis_steps
from .stages import ANALYSIS, ANALYSIS_KEYS


class AnalysisWorkflow(StagedAnalysis):
    stages, analysis_keys, steps, final_id = ANALYSIS, ANALYSIS_KEYS, analysis_steps, "B01"
    label = "Mx 射频幅度与灵敏度扫描"

    def run_step(self, item):
        return analysis_steps.analyze_data(self.run_dir, self.config, self.params)

    def extra_outputs(self, item):
        names = {"comparison", "voltage", "gain", "spectra"}
        outputs = set()
        for row in self.config["points"]:
            if row.get("status") == "completed":
                prefix = row["prefix"]
                names.add(prefix + "_phase")
                outputs.update((prefix + "_segments.csv", prefix + "_asd.csv"))
        for name in names:
            outputs.update((name + ".png", name + ".pdf"))
            if (self.results / (name + ".chart.json")).exists():
                outputs.add(name + ".chart.json")
        return outputs


analyze = AnalysisWorkflow.analyze
main = AnalysisWorkflow.main


if __name__ == "__main__":
    main()
