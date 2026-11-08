## ADDED Requirements

### Requirement: Role analysis
The project SHALL document what the lab session role and `LabRole` allow and deny in the AWS Academy Learner Lab, and the method used to establish each finding (console, CLI, IAM policy simulator or Learner Lab README).

#### Scenario: Findings carry their method
- **WHEN** a reviewer opens the role analysis
- **THEN** each listed action has a result (allowed, implicit deny, explicit deny) and the method that produced it

#### Scenario: Session role and LabRole are distinguished
- **WHEN** a reviewer opens the role analysis
- **THEN** it states which identity the console and CLI run as, and which principals can assume `LabRole`

### Requirement: Read-only IAM policy in IaC
The project SHALL provide a CloudFormation template for a customer-managed IAM policy that allows only viewing resource metadata and grants no write access and no access to stored data.

#### Scenario: No write actions
- **WHEN** a reviewer reads the policy statements
- **THEN** every allowed action is a Describe, List or Get action on resource metadata

#### Scenario: Data reads are explicitly denied
- **WHEN** another policy granting data reads is attached alongside it
- **THEN** reads of object contents, secrets, parameters and table items remain denied by an explicit Deny statement

### Requirement: Assumable role in IaC
The project SHALL provide a CloudFormation template for a role that carries the read-only policy and whose trust policy allows a parameterised principal to assume it.

#### Scenario: Role template is valid but refused
- **WHEN** the template is deployed in the Learner Lab
- **THEN** CloudFormation reports CREATE_FAILED with an IAM authorisation error, and the project keeps that event as evidence together with an explanation of the refusal
