"""A registered, read-only tool example used by automatic research."""
from pydantic import BaseModel, ConfigDict, Field


class DatasetOverviewInput(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    task_id: str = Field(alias="taskId", min_length=1, max_length=128)
    dataset_id: str = Field(alias="datasetId", min_length=1, max_length=128)


def register_tools(registry):
    from .tool_registry import ToolDefinition, ToolRegistryError

    def overview(value: DatasetOverviewInput):
        records, total, _, error = registry.result_service.get_records_page(
            value.task_id, value.dataset_id, 0, 20, "",
        )
        if error:
            raise ToolRegistryError("TOOL_EXECUTION_FAILED", "Dataset cannot be read.")
        return {
            "taskId": value.task_id, "datasetId": value.dataset_id,
            "recordCount": total, "sampleCount": len(records),
            "titles": [record.normalized.get("title") for record in records],
        }

    registry.register(ToolDefinition(
        name="dataset_overview",
        description="Inspect a collected dataset's total count and up to 20 titles without a model request.",
        inputSchema=DatasetOverviewInput.model_json_schema(),
    ), DatasetOverviewInput, overview)
