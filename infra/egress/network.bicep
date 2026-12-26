// Egress control for MAF-OBO, network side (owned by the security/platform team, not the agent developers).
// A VNet with a subnet for a Container Apps workload-profile environment, the two Azure Firewall subnets, and a route
// table that sends all outbound traffic from the Container Apps subnet to the firewall. firewall.bicep adds the firewall.
// Without the firewall the default route has no next hop, so the agent has no outbound access at all (fails closed).
targetScope = 'resourceGroup'

param location string = resourceGroup().location
param namePrefix string = 'mafobo-egress'
param addressSpace string = '10.60.0.0/22'
param containerAppsSubnet string = '10.60.0.0/24'
param firewallSubnet string = '10.60.1.0/26'
param firewallManagementSubnet string = '10.60.1.64/26'
@description('Private IP of the firewall: the first usable address in the firewall subnet.')
param firewallPrivateIp string = '10.60.1.4'

resource routes 'Microsoft.Network/routeTables@2024-05-01' = {
  name: 'rt-${namePrefix}'
  location: location
  properties: {
    disableBgpRoutePropagation: true
    routes: [
      {
        name: 'all-egress-to-firewall'
        properties: {
          addressPrefix: '0.0.0.0/0'
          nextHopType: 'VirtualAppliance'
          nextHopIpAddress: firewallPrivateIp
        }
      }
    ]
  }
}

resource vnet 'Microsoft.Network/virtualNetworks@2024-05-01' = {
  name: 'vnet-${namePrefix}'
  location: location
  properties: {
    addressSpace: { addressPrefixes: [addressSpace] }
    subnets: [
      {
        name: 'snet-containerapps'
        properties: {
          addressPrefix: containerAppsSubnet
          routeTable: { id: routes.id }
          delegations: [{ name: 'containerapps', properties: { serviceName: 'Microsoft.App/environments' } }]
        }
      }
      {
        name: 'AzureFirewallSubnet'
        properties: { addressPrefix: firewallSubnet }
      }
      {
        name: 'AzureFirewallManagementSubnet'
        properties: { addressPrefix: firewallManagementSubnet }
      }
    ]
  }
}

output vnetName string = vnet.name
output containerAppsSubnetId string = vnet.properties.subnets[0].id
output containerAppsSubnetPrefix string = containerAppsSubnet
output firewallPrivateIp string = firewallPrivateIp
