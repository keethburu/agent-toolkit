# Strategic objective: Maximise unattended productive agent execution

## Motivation

Development has repeatedly stalled due to harness deficiencies, requiring manual intervention and leaving substantial engineering capacity unused.

The objective is not to build a better harness for its own sake, but to establish a reliable, largely autonomous software development operation that requires minimal human supervision.

## Primary KPI: Productive autonomy ratio

Productive autonomy ratio = productive execution time / available unattended time.

Target: **90% productive autonomy during unattended execution windows.** This is an objective, not a measured baseline.

Productive execution must translate into verified, usable results – not merely agent activity or token consumption. Count each productive minute of elapsed time only once, even when workers run in parallel.

## Design principles

- **Self-recovery:** Automatically recover from transient failures.
- **Fault isolation:** One blocked task must not stall unrelated work.
- **Continuous dispatch:** Pick up the next eligible task without human intervention.
- **Resource elasticity:** Handle quota exhaustion and compute constraints automatically.
- **Quality preservation:** Never bypass quality gates to maintain throughput.
- **Observability:** Make failures, stalls, resource consumption and recovery actions measurable and diagnosable.
- **Cost efficiency:** Optimise for cost per verified outcome rather than cost per token.

## Success metrics

- Productive autonomy ratio.
- Uninterrupted productive execution time.
- Frequency of required human intervention.
- Successfully completed and verified tasks per 24 hours.
- Time lost to infrastructure failures, categorised by root cause.
- Cost per successfully completed task.
- Quality gate failure and regression rates.

Report verified product outcomes separately from infrastructure improvements so time spent improving the tools cannot mask a slowdown in product delivery.

## Acceptance criteria

- Establish a measurable baseline using actual execution data.
- Support unattended execution windows of at least eight hours.
- Achieve a productive autonomy ratio of at least 90% consistently over seven days.
- Demonstrate automatic recovery from representative infrastructure failures.
- Preserve existing quality, security and spending controls.
- Produce concise reports identifying the remaining bottlenecks.

## Prioritisation policy

Prioritise harness improvements according to demonstrated lost productive capacity, rather than speculative benefits.

Once the target autonomy ratio is consistently achieved, further infrastructure improvements should compete with product development for priority.

The ultimate measure of success is increased delivery of verified product functionality per hour of human attention.
