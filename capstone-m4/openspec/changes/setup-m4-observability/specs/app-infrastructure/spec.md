## MODIFIED Requirements

### Requirement: Application stack
The application stack SHALL keep the M3 instances, placement and launch template unchanged, and SHALL add a CloudWatch dashboard, 14 alarms, an SNS topic with an optional e-mail subscription (`AlertEmail`), an ingress rule on the bench security group for TCP 8090 only when `AgentCidr` is set, and outputs `DashboardUrl`, `AlarmNames`, `AlertTopicArn`, `AgentGatewayUrl`; the `Milestone` output SHALL be `m4`.

#### Scenario: Upgrade from M3
- **WHEN** the M4 template is deployed over the M3 stack
- **THEN** the change set replaces no instance, and the replicas come back with their M3 data

#### Scenario: Gateway closed by default
- **WHEN** the stack is deployed without `AgentCidr`
- **THEN** the bench security group has no inbound rule

### Requirement: Bench host services
The release's `install.sh` SHALL install and start the monitor and the agent gateway on the bench host as user `kvstore`, and SHALL copy `config/agent.json` from the artifacts bucket to the coordinator.
