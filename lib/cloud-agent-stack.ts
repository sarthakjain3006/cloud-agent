import * as path from 'path';
import * as cdk from 'aws-cdk-lib';
import * as codebuild from 'aws-cdk-lib/aws-codebuild';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as events from 'aws-cdk-lib/aws-events';
import * as targets from 'aws-cdk-lib/aws-events-targets';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as s3assets from 'aws-cdk-lib/aws-s3-assets';
import * as secretsmanager from 'aws-cdk-lib/aws-secretsmanager';
import { Construct } from 'constructs';

export class CloudAgentStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props?: cdk.StackProps) {
    super(scope, id, props);

    const bucketName = new cdk.CfnParameter(this, 'LogBucketName', {
      type: 'String',
      description: 'Existing S3 bucket containing logs and receiving review artifacts',
    });
    const openAISecretArn = new cdk.CfnParameter(this, 'OpenAISecretArn', {
      type: 'String',
      description: 'Secrets Manager ARN containing OPENAI_API_KEY',
      noEcho: true,
    });
    const githubSecretArn = new cdk.CfnParameter(this, 'GitHubSecretArn', {
      type: 'String',
      description: 'Secrets Manager ARN containing token, owner, repo, and optional base_branch',
      noEcho: true,
    });
    const logPrefix = new cdk.CfnParameter(this, 'LogPrefix', { type: 'String', default: 'logs/' });
    const approvalLabel = new cdk.CfnParameter(this, 'ImplementationApprovalLabel', {
      type: 'String', default: 'agent-approved',
    });

    const bucket = s3.Bucket.fromBucketName(this, 'LogBucket', bucketName.valueAsString);
    const openAISecret = secretsmanager.Secret.fromSecretCompleteArn(this, 'OpenAISecret', openAISecretArn.valueAsString);
    const githubSecret = secretsmanager.Secret.fromSecretCompleteArn(this, 'GitHubSecret', githubSecretArn.valueAsString);

    const incidents = new dynamodb.Table(this, 'IncidentTable', {
      partitionKey: { name: 'incident_id', type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      pointInTimeRecoverySpecification: { pointInTimeRecoveryEnabled: true },
      encryption: dynamodb.TableEncryption.AWS_MANAGED,
      removalPolicy: cdk.RemovalPolicy.RETAIN,
    });
    incidents.addGlobalSecondaryIndex({
      indexName: 'status-created-index',
      partitionKey: { name: 'status', type: dynamodb.AttributeType.STRING },
      sortKey: { name: 'created_at', type: dynamodb.AttributeType.STRING },
      projectionType: dynamodb.ProjectionType.ALL,
    });

    const workerAsset = new s3assets.Asset(this, 'ImplementationWorkerAsset', {
      path: path.join(__dirname, '..', 'worker_src'),
    });
    const implementationProject = new codebuild.Project(this, 'ImplementationProject', {
      timeout: cdk.Duration.minutes(60),
      queuedTimeout: cdk.Duration.minutes(30),
      environment: {
        buildImage: codebuild.LinuxBuildImage.STANDARD_7_0,
        computeType: codebuild.ComputeType.SMALL,
        privileged: false,
        environmentVariables: {
          INCIDENT_TABLE: { value: incidents.tableName },
          OPENAI_API_KEY_SECRET_ARN: { value: openAISecret.secretArn },
          GITHUB_SECRET_ARN: { value: githubSecret.secretArn },
          ARTIFACT_BUCKET: { value: bucket.bucketName },
          OPENAI_MODEL: { value: 'gpt-5.4-mini' },
          WORKER_ASSET_BUCKET: { value: workerAsset.s3BucketName },
          WORKER_ASSET_KEY: { value: workerAsset.s3ObjectKey },
        },
      },
      buildSpec: codebuild.BuildSpec.fromObject({
        version: '0.2',
        phases: {
          install: {
            'runtime-versions': { python: '3.12' },
            commands: [
              'mkdir -p /tmp/worker',
              'aws s3 cp "s3://${WORKER_ASSET_BUCKET}/${WORKER_ASSET_KEY}" /tmp/worker.zip',
              'unzip -q /tmp/worker.zip -d /tmp/worker',
              'python -m pip install -q -r /tmp/worker/requirements.txt',
            ],
          },
          build: { commands: ['python /tmp/worker/implement.py'] },
        },
      }),
    });
    workerAsset.grantRead(implementationProject);
    implementationProject.addToRolePolicy(new iam.PolicyStatement({
      actions: ['dynamodb:GetItem', 'dynamodb:UpdateItem'], resources: [incidents.tableArn],
    }));
    openAISecret.grantRead(implementationProject);
    githubSecret.grantRead(implementationProject);
    implementationProject.addToRolePolicy(new iam.PolicyStatement({
      actions: ['s3:GetObject'], resources: [bucket.arnForObjects('reviews/*')],
    }));

    const commonEnvironment = {
      INCIDENT_TABLE: incidents.tableName,
      OPENAI_MODEL: 'gpt-5.4-mini',
      MAX_INCIDENTS_PER_RUN: '10',
    };
    const lambdaCode = lambda.Code.fromAsset(path.join(__dirname, '..', 'dist', 'lambda'));

    const watcher = this.agentFunction('Watcher', 'watcher.handler', lambdaCode, {
      ...commonEnvironment,
      LOG_BUCKET: bucket.bucketName,
      LOG_PREFIX: logPrefix.valueAsString,
      OPENAI_API_KEY_SECRET_ARN: openAISecret.secretArn,
      LOOKBACK_MINUTES: '70',
      MAX_FILES_PER_RUN: '10',
      MAX_LOG_BYTES: '200000',
      MAX_OUTPUT_TOKENS: '5000',
    });
    watcher.addToRolePolicy(new iam.PolicyStatement({
      actions: ['dynamodb:GetItem', 'dynamodb:PutItem'], resources: [incidents.tableArn],
    }));
    openAISecret.grantRead(watcher);
    watcher.addToRolePolicy(new iam.PolicyStatement({
      actions: ['s3:ListBucket'], resources: [bucket.bucketArn],
      conditions: { StringLike: { 's3:prefix': [`${logPrefix.valueAsString}*`] } },
    }));
    watcher.addToRolePolicy(new iam.PolicyStatement({
      actions: ['s3:GetObject'], resources: [bucket.arnForObjects(`${logPrefix.valueAsString}*`)],
    }));

    const implementer = this.agentFunction('Implementer', 'implementer.handler', lambdaCode, {
      ...commonEnvironment,
      GITHUB_SECRET_ARN: githubSecret.secretArn,
      IMPLEMENTATION_PROJECT: implementationProject.projectName,
      IMPLEMENTATION_APPROVAL_LABEL: approvalLabel.valueAsString,
      MAX_REVIEW_ROUNDS: '2',
    });
    implementer.addToRolePolicy(new iam.PolicyStatement({
      actions: ['dynamodb:UpdateItem'], resources: [incidents.tableArn],
    }));
    implementer.addToRolePolicy(new iam.PolicyStatement({
      actions: ['dynamodb:Query'], resources: [`${incidents.tableArn}/index/status-created-index`],
    }));
    githubSecret.grantRead(implementer);
    implementer.addToRolePolicy(new iam.PolicyStatement({
      actions: ['codebuild:StartBuild', 'codebuild:BatchGetBuilds'], resources: [implementationProject.projectArn],
    }));

    const reviewer = this.agentFunction('Reviewer', 'reviewer.handler', lambdaCode, {
      ...commonEnvironment,
      ARTIFACT_BUCKET: bucket.bucketName,
      OPENAI_API_KEY_SECRET_ARN: openAISecret.secretArn,
      GITHUB_SECRET_ARN: githubSecret.secretArn,
      MAX_OUTPUT_TOKENS: '8000',
    });
    reviewer.addToRolePolicy(new iam.PolicyStatement({
      actions: ['dynamodb:UpdateItem'], resources: [incidents.tableArn],
    }));
    reviewer.addToRolePolicy(new iam.PolicyStatement({
      actions: ['dynamodb:Query'], resources: [`${incidents.tableArn}/index/status-created-index`],
    }));
    openAISecret.grantRead(reviewer);
    githubSecret.grantRead(reviewer);
    reviewer.addToRolePolicy(new iam.PolicyStatement({
      actions: ['s3:PutObject'], resources: [bucket.arnForObjects('reviews/*')],
    }));

    this.schedule('WatcherHourly', events.Schedule.rate(cdk.Duration.hours(1)), watcher);
    this.schedule('ImplementerPoll', events.Schedule.rate(cdk.Duration.minutes(5)), implementer);
    this.schedule('ReviewerPoll', events.Schedule.rate(cdk.Duration.minutes(5)), reviewer);

    new cdk.CfnOutput(this, 'IncidentTableName', { value: incidents.tableName });
    new cdk.CfnOutput(this, 'ImplementationProjectName', { value: implementationProject.projectName });
    new cdk.CfnOutput(this, 'WatcherFunctionName', { value: watcher.functionName });
    new cdk.CfnOutput(this, 'ImplementerFunctionName', { value: implementer.functionName });
    new cdk.CfnOutput(this, 'ReviewerFunctionName', { value: reviewer.functionName });
  }

  private agentFunction(id: string, handler: string, code: lambda.Code, environment: Record<string, string>): lambda.Function {
    const logGroup = new logs.LogGroup(this, `${id}LogGroup`, {
      retention: logs.RetentionDays.ONE_MONTH,
      removalPolicy: cdk.RemovalPolicy.DESTROY,
    });
    return new lambda.Function(this, `${id}Function`, {
      runtime: lambda.Runtime.PYTHON_3_12,
      architecture: lambda.Architecture.X86_64,
      handler,
      code,
      timeout: cdk.Duration.minutes(5),
      memorySize: 512,
      logGroup,
      environment,
    });
  }

  private schedule(id: string, schedule: events.Schedule, fn: lambda.Function): void {
    const rule = new events.Rule(this, id, { schedule, enabled: true });
    rule.addTarget(new targets.LambdaFunction(fn, {
      retryAttempts: 2,
      maxEventAge: cdk.Duration.hours(2),
    }));
  }
}
