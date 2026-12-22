package buildinfo

// ProductName identifies this fork without claiming to be a provider's client.
const ProductName = "HachimiGateway"

// ProductVersion is independent of the upstream compatibility version.
var ProductVersion = "0.1.0-dev"

// UserAgent is used only where the gateway owns the default client identity.
func UserAgent() string {
	return ProductName + "/" + ProductVersion
}
