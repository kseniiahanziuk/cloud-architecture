## ADDED Requirements

### Requirement: Change preview and drift detection
The project SHALL demonstrate a change set before a stack update and drift detection after a manual change.

#### Scenario: Change set shows the planned update
- **WHEN** an edited template is submitted as a change set
- **THEN** the change set lists each affected resource, the action and whether replacement is required

#### Scenario: Drift is detected
- **WHEN** a resource in the network stack is modified in the console
- **THEN** drift detection reports that resource as MODIFIED with expected and actual values

### Requirement: Milestone 2 quota review
The project SHALL list the AWS service quotas and Learner Lab limits that can constrain Milestone 2, with their values in this lab.

#### Scenario: Limits are recorded with their source
- **WHEN** a reviewer opens the quota review
- **THEN** each limit has a value and a source (Service Quotas console or Learner Lab README)

### Requirement: Milestone 2 budget
The project SHALL estimate the monthly cost of Milestone 2 with two shards and compare it with the lab budget.

#### Scenario: Budget states its assumptions
- **WHEN** a reviewer opens the budget
- **THEN** it states the assumed topology, gives a 24/7 figure and a lab-hours figure, shows the effect of a NAT gateway, and compares the totals with the remaining lab budget

### Requirement: Recreatability
The project SHALL tear the network stack down and recreate it from IaC alone, recording the duration and what failed on the first attempt.

#### Scenario: Stack is rebuilt from the repository
- **WHEN** the network stack is deleted and recreated from `iac/network.yaml`
- **THEN** it reaches CREATE_COMPLETE, and the record lists both durations and every failure encountered
