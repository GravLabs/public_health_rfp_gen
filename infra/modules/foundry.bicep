// Unified Azure AI Foundry resource — replaces the old openai.bicep (kind:
// 'OpenAI') + ai-foundry.bicep (legacy Microsoft.MachineLearningServices Hub +
// Project) split. A single Microsoft.CognitiveServices/accounts resource with
// kind 'AIServices' and allowProjectManagement:true serves the exact same
// classic OpenAI REST routes (/openai/deployments/{name}/chat/completions)
// as the old 'OpenAI'-kind account -- confirmed via Azure's own OpenAI API
// backward-compatibility guarantee -- while also exposing a real Foundry
// Project (Studio, connections, eval-run tracking) and native Content Safety
// (/contentsafety/*) on the same resource, with no separate ML Workspace Hub
// and no dedicated non-HNS storage account needed.
param name string
param location string
param tags object = {}
param identityPrincipalId string
param gptModelName string = 'gpt-6-sol'
param gptModelVersion string = '2026-09-22'
param embeddingModelName string = 'text-embedding-3-small'
param searchEndpoint string = ''

resource account 'Microsoft.CognitiveServices/accounts@2025-06-01' = {
  name: name
  location: location
  tags: tags
  kind: 'AIServices'
  sku: {
    name: 'S0'
  }
  properties: {
    customSubDomainName: name
    publicNetworkAccess: 'Enabled'
    allowProjectManagement: true
  }
  identity: {
    type: 'SystemAssigned'
  }
}

resource project 'Microsoft.CognitiveServices/accounts/projects@2025-04-01-preview' = {
  parent: account
  name: '${name}-project'
  // The account accepts one write at a time. Without this order the project races
  // the model deployments and a first `azd up` can fail with RequestConflict.
  dependsOn: [embeddingDeployment]
  location: location
  tags: tags
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    displayName: 'Public Health RFP'
    description: 'Public Health Laboratory RFP generation POC'
  }
}

// AI Search connection — genuinely external to this account (unlike the OpenAI
// deployments below, which live natively on this account and need no
// connection object to be usable from the project). AAD auth, no keys, same
// as everywhere else in this project. Lets Foundry Studio's playground/prompt
// flow and any future agent tooling reference the corpus index directly.
resource searchConnection 'Microsoft.CognitiveServices/accounts/connections@2025-06-01' = if (!empty(searchEndpoint)) {
  parent: account
  name: 'search-connection'
  dependsOn: [project]
  properties: {
    category: 'CognitiveSearch'
    target: searchEndpoint
    authType: 'AAD'
    isSharedToAll: true
  }
}

resource gptDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: account
  name: gptModelName
  sku: {
    name: 'GlobalStandard'
    capacity: 30 // 30K TPM — sufficient for POC within budget
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: gptModelName
      version: gptModelVersion
    }
  }
}

// The mini deployment — name matches the model (gpt-6-luna), per the owner's
// 2026-12 model migration; the old deployment-name/model-name split is gone.
resource miniDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: account
  name: 'gpt-6-luna'
  dependsOn: [gptDeployment]
  sku: {
    name: 'GlobalStandard'
    capacity: 30
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: 'gpt-6-luna'
      version: '2026-09-22'
    }
  }
}

resource embeddingDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: account
  name: embeddingModelName
  dependsOn: [miniDeployment]
  sku: {
    // GlobalStandard, not Standard -- some regions (confirmed: southcentralus,
    // centralus) only offer GlobalStandard/DataZoneStandard for
    // text-embedding-3-small, not a region-pinned Standard SKU. The other two
    // deployments in this account already use GlobalStandard, so this also
    // makes all three consistent.
    name: 'GlobalStandard'
    capacity: 30
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: embeddingModelName
      version: '1'
    }
  }
}

// Grant managed identity "Cognitive Services User" (a97b65f3-...) -- despite
// the GUID being mislabeled "OpenAI User" in the old openai.bicep this
// replaces, `az role definition list` confirms a97b65f3-... is actually the
// broader "Cognitive Services User" role, not the narrower "Cognitive
// Services OpenAI User" (5e0bd9bd-...). The broad role already covers both
// OpenAI chat completions and Content Safety analyze-text on this
// multi-capability AIServices account, confirmed by both working live for
// the container's managed identity.
var cognitiveServicesUserRoleId = 'a97b65f3-24c7-4388-baec-2e87135dc908'

resource identityCognitiveServicesUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(account.id, identityPrincipalId, cognitiveServicesUserRoleId)
  scope: account
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', cognitiveServicesUserRoleId)
    principalId: identityPrincipalId
    principalType: 'ServicePrincipal'
  }
}

// Same role for whoever is running `azd up`/`az deployment` -- without this,
// the installing user has no data-plane access to their own newly-provisioned
// resource (confirmed live: a 401 PermissionDenied calling chat completions
// as the deploying user, despite having created the resource) -- needed for
// local debugging, ad-hoc smoke tests, and any install-time script that calls
// this endpoint under the operator's own login rather than the managed identity.
resource deployerCognitiveServicesUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(account.id, deployer().objectId, cognitiveServicesUserRoleId)
  scope: account
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', cognitiveServicesUserRoleId)
    principalId: deployer().objectId
    principalType: 'User'
  }
}

// "Cognitive Services User" above only covers the classic per-resource data
// plane (audience https://cognitiveservices.azure.com, used by the direct
// REST/SDK calls in main.py/indexer.py/the .NET orchestrator). The
// azure-ai-evaluation SDK's evaluators request a token for the newer
// Foundry-project audience instead (https://ai.azure.com/.default, its
// TokenScope.COGNITIVE_SERVICES_MANAGEMENT) -- confirmed live: without this
// role, calls fail with 401 "Principal does not have access to API/Operation"
// even with Cognitive Services User already granted. "Azure AI Developer" is
// the role for that surface, scoped to the project (not just the account).
var azureAiDeveloperRoleId = '64702f94-c441-49e6-a78b-ef80e0188fee'

resource identityAzureAiDeveloper 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(project.id, identityPrincipalId, azureAiDeveloperRoleId)
  scope: project
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', azureAiDeveloperRoleId)
    principalId: identityPrincipalId
    principalType: 'ServicePrincipal'
  }
}

resource deployerAzureAiDeveloper 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(project.id, deployer().objectId, azureAiDeveloperRoleId)
  scope: project
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', azureAiDeveloperRoleId)
    principalId: deployer().objectId
    principalType: 'User'
  }
}

output endpoint string = account.properties.endpoint
output resourceId string = account.id
output name string = account.name
output projectEndpoint string = 'https://${account.name}.services.ai.azure.com/api/projects/${project.name}'
output projectName string = project.name
