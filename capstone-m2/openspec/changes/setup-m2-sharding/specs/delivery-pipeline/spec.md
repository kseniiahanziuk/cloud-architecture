## ADDED Requirements

### Requirement: Test stage
Every push and pull request SHALL run the Python tests on Python 3.9, lint all CloudFormation templates, and build the YCSB binding.

#### Scenario: Failing test blocks deploy
- **WHEN** a test fails
- **THEN** the `deploy` job does not run

### Requirement: Deploy stage
A push to `main` or a manual start SHALL deploy the network, artifacts and application stacks through CloudFormation, upload the release, and move every node to it.

#### Scenario: Application-only change
- **WHEN** a commit changes only Python code
- **THEN** all three stacks report no infrastructure change except the `AppVersion` tag, and every node reports the new version

#### Scenario: Infrastructure change
- **WHEN** a commit changes `capstone-m2/iac/app.yaml`
- **THEN** the change is applied by CloudFormation in the same run

#### Scenario: Missing credentials
- **WHEN** the repository has no AWS secrets
- **THEN** the deploy job ends successfully with a notice and changes nothing

### Requirement: Rollout verification
The pipeline SHALL fail unless every node reports the deployed version and a healthy service after the deploy, and the coordinator reports all shards registered, within 10 minutes.

#### Scenario: Node does not come back
- **WHEN** a node does not publish a fresh status with the new version within 10 minutes
- **THEN** the run fails and its summary names the node

### Requirement: Rollback
A manual run SHALL accept an earlier version and deploy it without rebuilding.

#### Scenario: Roll back
- **WHEN** the workflow is started by hand with `version=<older sha>` whose release is in the bucket
- **THEN** the nodes run that version
