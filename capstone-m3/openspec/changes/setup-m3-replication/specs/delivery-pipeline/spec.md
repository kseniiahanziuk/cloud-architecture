## MODIFIED Requirements

### Requirement: Test job
The pipeline SHALL run the unit and HTTP tests on Python 3.9, lint the templates, and run a short YCSB load and run through the binding against a local cluster of a coordinator and two shards of three replicas.

#### Scenario: Pull request
- **WHEN** a pull request changes `capstone-m3/`
- **THEN** `m3-pipeline` runs the test job, and `m2-pipeline` does not deploy

### Requirement: Rollout verification
`deploy.sh` SHALL wait until every node reports the deployed version and the coordinator lists both shards with a leader and three replicas `up`.

#### Scenario: Replicas still catching up
- **WHEN** a follower has not registered yet because it is catching up
- **THEN** the wait reports "catching up with its leader" for that node and continues waiting
