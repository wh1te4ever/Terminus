#import "krw.h"
#import "transport.h"

NS_ASSUME_NONNULL_BEGIN

@interface KRWContext : NSObject

@property(nonatomic, readonly) uint64_t slide;
@property(nonatomic, readonly) uint64_t runtimeKernelBase;
@property(nonatomic, readonly) uint64_t scratchAddress;
@property(nonatomic, readonly, getter=isReady) BOOL ready;
@property(nonatomic, readonly, getter=isStaged) BOOL staged;
@property(nonatomic, readonly, copy) NSString *lastError;

- (instancetype)initWithLogger:(krw_log_block_t)logger;
- (void)setSuppressLogging:(BOOL)suppress;
- (BOOL)initializeWithError:(NSError **)error;
- (BOOL)zero64AtAddress:(uint64_t)address error:(NSError **)error;
- (BOOL)write64MaxAtAddress:(uint64_t)address
                       value:(uint64_t)value
                       error:(NSError **)error;
- (BOOL)write64AtAddress:(uint64_t)address
                    value:(uint64_t)value
                    error:(NSError **)error;
- (BOOL)read64AtAddress:(uint64_t)address
                   value:(uint64_t * _Nullable)value
                   error:(NSError **)error;

@end

// Methods used by the serialized C API. They stay out of krw.h so callers
// cannot accidentally bypass krw_init/krw_kreadbuf/krw_kwritebuf locking.
@interface KRWContext (InternalAPI)

@property(nonatomic, readwrite, getter=isReady) BOOL ready;
@property(nonatomic, readonly) uint64_t capabilities;
@property(nonatomic, readonly, copy) NSString *profileIdentifier;
@property(nonatomic, readonly) size_t bulkReadWindowSize;
/// YES where a requested zero must not go to the native zero carrier, because
/// that carrier's store is transient on this row and the parser republishes
/// over it. Such a row has a lasting zero only inside the lowering carrier's
/// admissible span; any NONZERO value is exact at any canonical address.
@property(nonatomic, readonly) BOOL zeroNeedsExactRoute;
/// What the last sealed-exact write left ABOVE the caller's span, measured
/// rather than asserted. NO means the clean write stopped at a guard qword
/// that held zero: the caller's own bytes are exact and verified, but one
/// qword past the printed envelope still holds the lowering carrier's
/// collateral. Any harness that reads past the envelope must consult this.
@property(nonatomic, readonly) BOOL lastWriteRestoredNeighbors;
@property(nonatomic, readonly) uint64_t reversibleScratchBase;
@property(nonatomic, readonly) size_t reversibleScratchSize;
@property(nonatomic, readonly) BOOL prefersBulkProof;

- (void)recordAPIEvent:(NSString *)line;
- (BOOL)teardownWithError:(NSError **)error;
- (BOOL)cleanReadAtAddress:(uint64_t)address
                    output:(void *)output
                      size:(size_t)size
                     error:(NSError **)error;
- (BOOL)beginBulkReadSessionWithError:(NSError **)error;
- (BOOL)bulkReadAtAddress:(uint64_t)address
                   output:(void *)output
                     size:(size_t)size
                    error:(NSError **)error;
- (BOOL)observedWrite64AtAddress:(uint64_t)address
                           value:(uint64_t)value
                           error:(NSError **)error;
- (BOOL)write64MaxAtAddress:(uint64_t)address
                       value:(uint64_t)value
                  loadResult:(KRWModelLoadResult * _Nullable * _Nullable)loadResult
                       error:(NSError **)error;
- (BOOL)write64ExactAtAddress:(uint64_t)address
                         value:(uint64_t)value
                         error:(NSError **)error;
- (BOOL)observedWriteBufferAtAddress:(uint64_t)address
                               input:(const void *)input
                                size:(size_t)size
                               error:(NSError **)error;
- (BOOL)runBulkProbeWithError:(NSError **)error;
- (BOOL)supportsStableSocketCarrier;
- (BOOL)isStableSocketCarrierActive;
- (BOOL)openStableSocketCarrierWithError:(NSError **)error;
- (void)markStableSocketCarrierANEStopped;
- (BOOL)socketCarrierReadAtAddress:(uint64_t)address
                           output:(void *)output
                             size:(size_t)size
                            error:(NSError **)error;
- (BOOL)socketCarrierWriteAtAddress:(uint64_t)address
                              input:(const void *)input
                               size:(size_t)size
                              error:(NSError **)error;
- (BOOL)closeStableSocketCarrierWithError:(NSError **)error;
/// Walks every offset the socket carrier needs and stops immediately before the
/// irreversible max store to socketAddress + 0x90, so a wrong struct offset
/// shows up as a log line instead of as a panic. Pass dryRun:YES with
/// keepCarrier:NO; it installs nothing and writes nothing.
- (BOOL)runSocketMbufProbeKeepingCarrier:(BOOL)keepCarrier
                                  dryRun:(BOOL)dryRun
                                   error:(NSError **)error;
- (BOOL)endBulkReadSessionWithError:(NSError **)error;
- (BOOL)isBulkReadSessionActive;
- (BOOL)cleanWriteAtAddress:(uint64_t)address
                      input:(const void *)input
                       size:(size_t)size
                      error:(NSError **)error;
- (BOOL)quiesceTransportWithTimeout:(NSTimeInterval)timeout
                              error:(NSError **)error;
- (BOOL)runProofWithError:(NSError **)error;

@end

/// Turns the stable socket carrier on or off for this process.  Off by
/// default even where kSocketTargets has a matching row: see the comment on
/// gSocketCarrierOptIn for why a row alone must not switch seven call sites.
FOUNDATION_EXPORT void KRWSetSocketCarrierEnabled(BOOL enabled);
/// Requests the read-only dry run instead of a real carrier.  Ignored when the
/// full carrier is enabled, so the two can never both be in force.
FOUNDATION_EXPORT void KRWSetSocketCarrierDryRun(BOOL dryRun);
FOUNDATION_EXPORT BOOL KRWSocketCarrierDryRunRequested(void);

NS_ASSUME_NONNULL_END
