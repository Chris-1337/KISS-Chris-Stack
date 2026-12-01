# Host the same secured Function on Container Apps Consumption if Flex fails

Type: task (conditional hosting fallback)
Status: completed
Blocked by:
Claimed by: root

## Target and textual goal

The owner explicitly approved the conditional move on 2026-12-01, including the required Container Apps environment, private registry and diagnostics workspace in the original `software-fabrik` resource group, Germany West Central. Preserve the same Azure Functions contract, scoped managed identity data roles, exact approved receiver application source, 256 KiB admission and fixed slot/date bounds. Use one effective receiver with external TLS-only ingress, key-based platform authentication and application enrollment binding. Do not copy any static production credential, accept anonymous uploads, or add user-role grants to KPI data. Keep the failed Flex deployment unmodified as evidence until replacement readiness and preserve the existing KPI Blob account and history.

## Proof and boundaries

- Compare the seven original ZIP entries byte-for-byte before creating the minimal disposable official Functions image. Record the pinned base/image digest and own exact registry/source scope. No plugin code changes or publication.
- Secure infrastructure via authenticated private ACR pulls, shared-key-disabled host storage, separately scoped managed identity and min 0/max 1 HTTP scale. Verify actual TLS, Function auth, no public data reads and empty enrollment before granting any KPI writer role.
- Exact live external isolated client tests, authorization, history and cleanup remain part of the integrated Azure delivery ticket. Keep contractual evidence separate from facts inferred about Flex.

The final no-key Flex restart probe remained HTTP 503. The two exact Log Analytics tables returned 36 successful, empty queries in the bounded window, with the temporary setting and workspace removed from active use (`C:/jtmp/kiss-kpi-intake/function-startup-monitor-final-20261201.json`). This satisfies the owner-approved fallback condition without claiming a proven Azure root cause. The local official Functions image registers exactly the intended authenticated route; in-container no-key POST returned 401, and seven source entries match the approved ZIP byte-for-byte.

Internal ACA acceptance passed on the actual Consumption app and registry digest `sha256:7e2117f332ce0519780f2fb665d8607313a17ecac2dc6e41905b4594e3999264`. Revision `ca-swf-kpi-marv1n--p529e8aec529d` denied missing and wrong keys with HTTP 401, passed the approved per-function mounted key to JSON validation (400/415), and denied GET (404). Revision `--pe295289d583d` confirmed the old key returned 401 with the secret, mount, and enrollment removed. HTTPS-only internal ingress and no KPI writer were verified after cleanup. The preview CLI key operations failed against this image. The documented `containerapps` provider and protected ARM secret mount supplied the verified path. Evidence `C:/jtmp/kiss-kpi-aca-20261201/internal-secret-receipt.json`.

Azure's stable ARM API rejected `allowScalingRuleOverride`. The verified deployment uses native Functions HTTP scaling and exact host admission controls. No-key HTTPS used TLS 1.3, the plaintext endpoint redirected, and the prior public URL returned 404 after restoring internal ingress. Final public acceptance, scoped writer and synthetic cleanup passed under [04](04-azure-delivery.md) on ready revision `--p610d58627b32`. The scope added one Consumption environment, Basic registry and runtime user-assigned identity. No additional operational Log Analytics workspace was needed.
