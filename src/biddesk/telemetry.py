"""OpenTelemetry to Application Insights, authenticated with the managed identity (local auth is
disabled on the App Insights resource, so an instrumentation key alone can't send telemetry).

Spans per run: biddesk.run > biddesk.research > invoke_agent > chat / execute_tool <tool>,
then biddesk.grounding, biddesk.rules, biddesk.propose, biddesk.approval. Prompt and response
text are NOT recorded (enable_sensitive_data=False); token counts, tool names and timings are.
"""
import logging

from .config import credential, settings

log = logging.getLogger("biddesk")


def setup() -> None:
    if not settings.appinsights:
        log.info("APPLICATIONINSIGHTS_CONNECTION_STRING not set; telemetry disabled")
        return
    from agent_framework.observability import create_resource, enable_instrumentation
    from azure.monitor.opentelemetry import configure_azure_monitor

    configure_azure_monitor(connection_string=settings.appinsights, credential=credential(),
                            resource=create_resource(), enable_live_metrics=False)
    enable_instrumentation(enable_sensitive_data=False)
    if settings.agent_backend == "foundry":
        # GenAI spans for azure-ai-projects / Responses calls; message content stays off.
        from azure.ai.projects.telemetry import AIProjectInstrumentor
        AIProjectInstrumentor().instrument(enable_content_recording=False)
    log.info("telemetry -> Application Insights")
