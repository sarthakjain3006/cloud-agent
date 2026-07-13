const fs = require('fs');
const path = require('path');

const template = JSON.parse(fs.readFileSync(
  path.join(__dirname, '..', 'cdk.out', 'CloudAgentStack.template.json'), 'utf8'));
const resources = Object.values(template.Resources || {});
const ofType = (type) => resources.filter((resource) => resource.Type === type);

function expectCount(type, count) {
  const actual = ofType(type).length;
  if (actual !== count) throw new Error(`Expected ${count} ${type}, found ${actual}`);
  return ofType(type);
}

const functions = expectCount('AWS::Lambda::Function', 3);
const handlers = new Set(functions.map((fn) => fn.Properties.Handler));
for (const handler of ['watcher.handler', 'implementer.handler', 'reviewer.handler']) {
  if (!handlers.has(handler)) throw new Error(`Missing Lambda handler ${handler}`);
}
for (const fn of functions) {
  if (fn.Properties.Runtime !== 'python3.12' || fn.Properties.Timeout !== 300) {
    throw new Error(`Incorrect Lambda runtime or timeout for ${fn.Properties.Handler}`);
  }
}

const rules = expectCount('AWS::Events::Rule', 3);
const schedules = rules.map((rule) => rule.Properties.ScheduleExpression).sort();
if (schedules.filter((value) => value === 'rate(5 minutes)').length !== 2 || !schedules.includes('rate(1 hour)')) {
  throw new Error(`Unexpected schedules: ${schedules.join(', ')}`);
}
for (const rule of rules) {
  if (rule.Properties.State !== 'ENABLED' || rule.Properties.Targets?.[0]?.RetryPolicy?.MaximumRetryAttempts !== 2) {
    throw new Error('A scheduled Lambda is missing its enabled state or retry policy');
  }
}

const [table] = expectCount('AWS::DynamoDB::Table', 1);
const indexes = table.Properties.GlobalSecondaryIndexes || [];
if (!indexes.some((index) => index.IndexName === 'status-created-index')) {
  throw new Error('DynamoDB status-created-index is missing');
}
if (!table.DeletionPolicy || table.DeletionPolicy !== 'Retain') {
  throw new Error('Incident table must be retained when the stack is deleted');
}

const [project] = expectCount('AWS::CodeBuild::Project', 1);
if (project.Properties.Environment.PrivilegedMode === true) {
  throw new Error('Implementation CodeBuild must not run privileged');
}
if (project.Properties.TimeoutInMinutes !== 60) {
  throw new Error('Implementation CodeBuild timeout must be 60 minutes');
}

expectCount('AWS::Logs::LogGroup', 3);
expectCount('AWS::Lambda::Permission', 3);

const policies = ofType('AWS::IAM::Policy');
const actions = policies.flatMap((policy) => policy.Properties.PolicyDocument.Statement)
  .flatMap((statement) => Array.isArray(statement.Action) ? statement.Action : [statement.Action]);
const forbidden = [
  /^iam:/i, /^s3:Delete/i, /^secretsmanager:(Put|Delete|Update)/i, /^lambda:/i,
  /^codebuild:Delete/i, /^dynamodb:(DeleteItem|Scan|BatchWriteItem)/i,
];
for (const action of actions) {
  if (action === '*' || forbidden.some((pattern) => pattern.test(action))) {
    throw new Error(`Forbidden IAM action: ${action}`);
  }
}
for (const required of ['dynamodb:PutItem', 'dynamodb:UpdateItem', 'secretsmanager:GetSecretValue', 'codebuild:StartBuild']) {
  if (!actions.includes(required)) throw new Error(`Missing required IAM action: ${required}`);
}

console.log('Three-agent synthesized infrastructure validation passed');
