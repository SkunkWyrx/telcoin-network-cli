using System.Net.Http.Headers;
using System.Text.Json.Nodes;

// All endpoints are private sidecars; native metrics themselves stay on loopback.
static class NativeConsensus {
    public static string Genesis(long chain) => chain switch {
        2017 => "0x3577ee7223cf0d9a1da1293fd12a47e0e45bb97afcd0427bccd4954cb704baef",
        731 => "0xbcda51a48a207f5571427193848b15ed4c07e38c8a45e773f2e91eb6ba36641e",
        _ => throw new InvalidOperationException("Unsupported observer network")
    };
    public static async Task<JsonNode> Read(HttpClient client,string address,long chain,CancellationToken cancel=default) {
        if(!System.Net.IPAddress.TryParse(address,out var ip) || ip.AddressFamily!=System.Net.Sockets.AddressFamily.InterNetwork)
            throw new InvalidOperationException("Expected private backend IPv4");
        var data=JsonNode.Parse(await client.GetStringAsync($"http://{address}:9090/status",cancel))!;
        if(data["source"]?.GetValue<string>()!="native-consensus" || data["chain_id"]?.GetValue<long>()!=chain ||
           data["genesis_hash"]?.GetValue<string>()!=Genesis(chain) || data["sample_stale"]?.GetValue<bool>()!=false ||
           data["rpc_healthy"]?.GetValue<bool>()!=true)throw new InvalidOperationException("Invalid or stale native status");
        return data;
    }
    public static bool Ready(JsonNode data) => data["ready"]?.GetValue<bool>()==true && data["metrics_valid"]?.GetValue<bool>()==true &&
        data["gossip_fresh"]?.GetValue<bool>()==true && data["network_ready"]?.GetValue<bool>()==true && data["observer"]?.GetValue<int>()==1;
    public static async Task<Dictionary<string,string>> Members(HttpClient client,Func<Task<string>> token,string root,string loadBalancer,string pool,CancellationToken cancel) {
        async Task<JsonNode> Arm(string id) {
            using var request=new HttpRequestMessage(HttpMethod.Get,"https://management.azure.com"+id+"?api-version=2024-05-01");
            request.Headers.Authorization=new AuthenticationHeaderValue("Bearer",await token());
            using var response=await client.SendAsync(request,cancel);response.EnsureSuccessStatusCode();
            return JsonNode.Parse(await response.Content.ReadAsStringAsync(cancel))!;
        }
        var lb=await Arm(root+"/providers/Microsoft.Network/loadBalancers/"+loadBalancer);
        var backend=lb["properties"]!["backendAddressPools"]!.AsArray().Single(p=>p!["name"]!.GetValue<string>()==pool)!;
        var members=new Dictionary<string,string>();
        foreach(var id in BackendInventory.NicConfigurationIds(backend)) {
            var nicId=id[..id.IndexOf("/ipConfigurations/",StringComparison.OrdinalIgnoreCase)];
            if(!nicId.StartsWith(root+"/providers/Microsoft.Network/networkInterfaces/",StringComparison.OrdinalIgnoreCase))throw new InvalidOperationException("Unexpected backend scope");
            var nic=await Arm(nicId);
            var vm=nic["properties"]?["virtualMachine"]?["id"]?.GetValue<string>();
            if(vm is null || !vm.StartsWith(root+"/providers/Microsoft.Compute/virtualMachines/",StringComparison.OrdinalIgnoreCase))throw new InvalidOperationException("Unexpected VM scope");
            var ip=nic["properties"]!["ipConfigurations"]!.AsArray().Single(p=>string.Equals(p!["id"]!.GetValue<string>(),id,StringComparison.OrdinalIgnoreCase));
            members[vm.Split('/').Last()]=ip!["properties"]!["privateIPAddress"]!.GetValue<string>();
        }
        return members;
    }
}
