# Prepare the isolated Azure runtime

Type: task (control-plane foundation)
Status: completed
Blocked by:
Claimed by: root

## Target and textual goal

Create the empty Python 3.12 Flex Function app `fa-swf-kpi-marv1n` and its dedicated runtime storage `stswfkpiruntime` in the approved `software-fabrik` resource group, Germany West Central. No receiver code, enrollment, KPI container permission, or snapshot may be installed during this ticket. Configure HTTPS, one instance and concurrency 1, body limit 256 KiB, managed identity, and disabled basic publishing authentication. Use the exact reviewed resource plan and leave the existing KPI data untouched.

## Evidence

Read-only preflight found both names available and Python 3.12 Flex eligible in the actual region. The implementation role provisions only this bounded foundation. The evaluation role reviews actual ARM properties, runtime storage identity protection and absence of KPI grants/routes before release. Its code quality gate belongs to the subsequent candidate deployment ticket. Preserve a recoverable configuration if a provider step fails.

Control-plane implementation receipt `C:/jtmp/kiss-kpi-intake/foundation-receipt.json`. Root independently queried actual ARM site, inherited KPI roles, and published functions. `C:/jtmp/kiss-kpi-intake/foundation-independent.json` confirmed Running, HTTPS, SystemAssigned, zero KPI grants and zero functions. No candidate code published in this phase.
