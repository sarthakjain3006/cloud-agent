#!/usr/bin/env node
import * as cdk from 'aws-cdk-lib';
import { CloudAgentStack } from '../lib/cloud-agent-stack';

const app = new cdk.App();

new CloudAgentStack(app, 'CloudAgentStack', {
  env: {
    account: process.env.CDK_DEFAULT_ACCOUNT,
    region: process.env.CDK_DEFAULT_REGION,
  },
  description: 'Cloud Agent incident-to-pull-request automation',
});
