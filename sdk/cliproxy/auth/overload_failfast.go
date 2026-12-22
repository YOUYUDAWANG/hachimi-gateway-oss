package auth

import "context"

type overloadFailFastKey struct{}

// WithOverloadFailFast marks a request whose caller has another model ready.
// A temporary upstream overload then ends the attempt at once instead of
// rotating credentials and retry rounds: the overload is on the provider side,
// and every further credential can cost another 20-30 seconds.
func WithOverloadFailFast(ctx context.Context) context.Context {
	if ctx == nil {
		ctx = context.Background()
	}
	return context.WithValue(ctx, overloadFailFastKey{}, true)
}

// OverloadFailFast reports whether the caller holds a fallback model.
func OverloadFailFast(ctx context.Context) bool {
	if ctx == nil {
		return false
	}
	enabled, _ := ctx.Value(overloadFailFastKey{}).(bool)
	return enabled
}

func stopForOverload(ctx context.Context, err error) bool {
	return OverloadFailFast(ctx) && isTemporaryOverloadError(err)
}
