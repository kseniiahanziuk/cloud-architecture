## MODIFIED Requirements

### Requirement: Deploy script
`capstone-m4/scripts/deploy.sh` SHALL create the agent key in SSM if missing, write its SHA-256 and the open tables to `s3://<bucket>/config/agent.json`, deploy the application stack over an M3 or M4 stack (refusing others), turn alarm actions off before restarting nodes and on again after the rollout (also when it fails), and pass `ALERT_EMAIL` and `AGENT_CIDR` as stack parameters when set.

#### Scenario: Deploy does not page
- **WHEN** a deploy reboots all nodes
- **THEN** no alarm e-mail about a node down is sent during the reboot

### Requirement: Pipeline
`m4-pipeline` SHALL run the tests on Python 3.9, `cfn-lint`, the YCSB smoke run, and on the same local cluster the MCP self-test through the gateway, a trace across nodes, the LWW demo and a check of the monitor's dry-run output; its deploy job SHALL replace `m3-pipeline`'s.
