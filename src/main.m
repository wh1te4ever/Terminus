#import "krw.h"

#import <UIKit/UIKit.h>
#import <sys/sysctl.h>

static NSString *SystemValue(const char *name)
{
    size_t size = 0;
    if (sysctlbyname(name, NULL, &size, NULL, 0) != 0 || size < 2) {
        return @"?";
    }

    NSMutableData *data = [NSMutableData dataWithLength:size];
    if (sysctlbyname(name, data.mutableBytes, &size, NULL, 0) != 0) {
        return @"?";
    }
    return [NSString stringWithUTF8String:data.bytes] ?: @"?";
}

@interface TerminusViewController : UIViewController
@property(nonatomic) UITextView *output;
@property(nonatomic) UIButton *runButton;
@property(nonatomic) UISegmentedControl *modeControl;
@property(nonatomic) NSMutableArray<NSString *> *pendingLogs;
@property(nonatomic) BOOL logFlushPending;
@property(nonatomic) BOOL running;
@property(nonatomic) BOOL autoStarted;
@end

@implementation TerminusViewController

- (NSString *)headerText
{
    return [NSString stringWithFormat:
        @"Terminus\n%@ / %@\n\nTap RUN TESTS to initialize and verify kernel I/O.\n",
        SystemValue("hw.machine"), SystemValue("kern.osversion")];
}

- (void)viewDidLoad
{
    [super viewDidLoad];
    self.view.backgroundColor = UIColor.blackColor;

    self.output = [UITextView new];
    self.output.translatesAutoresizingMaskIntoConstraints = NO;
    self.output.backgroundColor = UIColor.blackColor;
    self.output.textColor = UIColor.whiteColor;
    self.output.font = [UIFont monospacedSystemFontOfSize:12
                                                   weight:UIFontWeightRegular];
    self.output.editable = NO;
    self.output.alwaysBounceVertical = YES;
    self.output.text = self.headerText;
    self.pendingLogs = [NSMutableArray array];

    self.runButton = [UIButton buttonWithType:UIButtonTypeSystem];
    self.runButton.translatesAutoresizingMaskIntoConstraints = NO;
    self.runButton.backgroundColor = UIColor.whiteColor;
    self.runButton.tintColor = UIColor.blackColor;
    self.runButton.titleLabel.font = [UIFont monospacedSystemFontOfSize:14
                                                               weight:UIFontWeightSemibold];
    [self.runButton setTitle:@"RUN TESTS" forState:UIControlStateNormal];
    [self.runButton addTarget:self action:@selector(run)
             forControlEvents:UIControlEventTouchUpInside];

    // The socket carrier is a choice, not a default, and it has to be made
    // before krw_init: everything downstream keys off that one answer.  ANE is
    // the proven path.  DRY RUN walks every struct offset the carrier needs and
    // stops one instruction before the single irreversible store, so a wrong
    // offset prints instead of panicking -- run it first on a build whose
    // offsets are not yet proven.  SOCKET installs for real.
    self.modeControl = [[UISegmentedControl alloc] initWithItems:@[
        @"ANE", @"DRY RUN", @"SOCKET"]];
    self.modeControl.translatesAutoresizingMaskIntoConstraints = NO;
    self.modeControl.selectedSegmentIndex = 0;
    self.modeControl.selectedSegmentTintColor = UIColor.whiteColor;
    [self.modeControl setTitleTextAttributes:@{
        NSForegroundColorAttributeName: UIColor.whiteColor,
        NSFontAttributeName: [UIFont monospacedSystemFontOfSize:12
                                                         weight:UIFontWeightSemibold]
    } forState:UIControlStateNormal];
    [self.modeControl setTitleTextAttributes:@{
        NSForegroundColorAttributeName: UIColor.blackColor,
        NSFontAttributeName: [UIFont monospacedSystemFontOfSize:12
                                                         weight:UIFontWeightSemibold]
    } forState:UIControlStateSelected];

    [self.view addSubview:self.output];
    [self.view addSubview:self.modeControl];
    [self.view addSubview:self.runButton];
    UILayoutGuide *safe = self.view.safeAreaLayoutGuide;
    [NSLayoutConstraint activateConstraints:@[
        [self.output.topAnchor constraintEqualToAnchor:safe.topAnchor],
        [self.output.leadingAnchor constraintEqualToAnchor:safe.leadingAnchor
                                                  constant:12],
        [self.output.trailingAnchor constraintEqualToAnchor:safe.trailingAnchor
                                                   constant:-12],
        [self.output.bottomAnchor
            constraintEqualToAnchor:self.modeControl.topAnchor constant:-8],
        [self.modeControl.leadingAnchor
            constraintEqualToAnchor:self.output.leadingAnchor],
        [self.modeControl.trailingAnchor
            constraintEqualToAnchor:self.output.trailingAnchor],
        [self.modeControl.bottomAnchor
            constraintEqualToAnchor:self.runButton.topAnchor constant:-8],
        [self.modeControl.heightAnchor constraintEqualToConstant:32],
        [self.runButton.leadingAnchor constraintEqualToAnchor:self.output.leadingAnchor],
        [self.runButton.trailingAnchor constraintEqualToAnchor:self.output.trailingAnchor],
        [self.runButton.bottomAnchor constraintEqualToAnchor:safe.bottomAnchor
                                                    constant:-10],
        [self.runButton.heightAnchor constraintEqualToConstant:44],
    ]];
}

- (void)viewDidAppear:(BOOL)animated
{
    [super viewDidAppear:animated];
    if (self.autoStarted ||
        ![NSProcessInfo.processInfo.arguments containsObject:@"--auto"]) {
        return;
    }
    self.autoStarted = YES;
    [self run];
}

- (void)appendNow:(NSString *)line
{
    self.output.text = [self.output.text stringByAppendingFormat:@"%@\n", line];
    [self.output scrollRangeToVisible:NSMakeRange(self.output.text.length, 0)];
}

- (void)flushLogs
{
    if (!self.pendingLogs.count) return;
    [self appendNow:[self.pendingLogs componentsJoinedByString:@"\n"]];
    [self.pendingLogs removeAllObjects];
}

- (void)append:(NSString *)line
{
    if (!line.length) return;
    dispatch_async(dispatch_get_main_queue(), ^{
        [self flushLogs];
        [self appendNow:line];
    });
}

- (void)appendLog:(NSString *)line
{
    if (!line.length) return;
    dispatch_async(dispatch_get_main_queue(), ^{
        [self.pendingLogs addObject:line];
        if (self.logFlushPending) return;
        self.logFlushPending = YES;
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 250 * NSEC_PER_MSEC),
                       dispatch_get_main_queue(), ^{
            self.logFlushPending = NO;
            [self flushLogs];
        });
    });
}

- (void)appendStage:(NSString *)title
{
    [self append:[NSString stringWithFormat:@"\n== %@ ==", title]];
}

- (void)setRunTitle:(NSString *)title
{
    dispatch_async(dispatch_get_main_queue(), ^{
        [self.runButton setTitle:title forState:UIControlStateNormal];
    });
}

- (void)finish:(int)status
{
    dispatch_async(dispatch_get_main_queue(), ^{
        self.running = NO;
        self.modeControl.enabled = YES;
    self.runButton.enabled = status != KRWStatusOK;
        [self.runButton setTitle:status == KRWStatusOK ? @"PASS" : @"TRY AGAIN"
                         forState:UIControlStateNormal];
    });
}

- (void)run
{
    if (self.running) return;
    self.running = YES;
    self.runButton.enabled = NO;
    self.output.text = self.headerText;
    [self.runButton setTitle:@"INITIALIZING" forState:UIControlStateNormal];
    [self appendStage:@"1/2  Initialize"];
    [self append:@"Resolving KASLR and preparing the kernel primitive."];
    // Read the picker here, on the main thread, and freeze it for the run.
    NSInteger selectedMode = self.modeControl.selectedSegmentIndex;
    self.modeControl.enabled = NO;

    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        NSArray<NSString *> *arguments = NSProcessInfo.processInfo.arguments;
        // A launch argument wins, for runs driven from Xcode; otherwise the
        // on-screen picker decides.  Either way this lands before krw_init.
        int socketMode = (int)selectedMode;
        if ([arguments containsObject:@"--socket-carrier"]) socketMode = 1;
        else if ([arguments containsObject:@"--socket-dryrun"]) socketMode = 2;
        krw_set_socket_carrier(socketMode);
        if (socketMode != 0) {
            [self append:socketMode == 1
                ? @"Socket carrier: INSTALL. krw_init will open the carrier and "
                   @"stop the ANE. Opening it costs about twenty sequential ANE "
                   @"reads, so initialization will take minutes, and the store to "
                   @"so_rcv tail cannot be undone."
                : @"Socket carrier: DRY RUN. Every offset the carrier needs is "
                   @"read and checked, then it stops before the one irreversible "
                   @"store. Nothing is written and the ANE path still runs the "
                   @"proof. Look for SOCKET_MBUF_DRYRUN in the log."];
        }
        BOOL kaslrOnly = [arguments containsObject:@"--kaslr-only"];
        BOOL standardProofDuringInit =
            [arguments containsObject:@"--krw-proof"];
        BOOL bulkProofDuringInit =
            [arguments containsObject:@"--fast-bulk-rw-proof"];
        BOOL proofDuringInit = standardProofDuringInit || bulkProofDuringInit;
        krw_log_block_t logger = ^(NSString *line) {
            [self appendLog:line];
        };
        int status = krw_init(logger);

        if (status == KRWStatusSlideStaged) {
            if (kaslrOnly) {
                [self appendStage:@"PASS"];
                [self append:@"KASLR slide resolved and cached for this boot."];
                [self finish:KRWStatusOK];
                return;
            }
            [self append:@"KASLR slide cached. Continuing initialization."];
            status = krw_init(logger);
        }
        if (status != KRWStatusOK) {
            [self appendStage:@"FAIL"];
            [self append:krw_last_error() ?: @"Initialization failed."];
            [self finish:status];
            return;
        }

        NSString *machine = [SystemValue("hw.machine") lowercaseString];
        NSString *build = SystemValue("kern.osversion");
        // A zero read guard is reported only after this session has opened
        // its socket carrier and stopped ANE. Select its cleanup path from
        // that live state rather than from a fixed device name.
        KRWInfo sessionInfo = krw_info();
        BOOL stableSocket = sessionInfo.primitiveReadSize == sizeof(uint64_t) &&
            sessionInfo.sourceGuardSize == 0;
        NSString *suite = @"kernel I/O conformance";
        if (stableSocket) {
            suite = @"stable socket regression";
        } else if (bulkProofDuringInit) {
            suite = @"bulk regression";
        } else if ([machine isEqualToString:@"iphone19,4"] &&
                   [build isEqualToString:@"24A94425"]) {
            suite = @"libkrw conformance";
        }
        // A ROW WITH VALIDATED CARRIERS DOES NOT RE-EARN ITS PROOF EVERY LAUNCH.
        // The conformance suite is the run: on iPhone12,3 / 24A446 it was
        // 849 s of the 974 s wall clock, against 1.1 s of actual ANE carrier
        // time per read. What it demonstrates -- a kernel read, an exact
        // write, the lowering, a byte-for-byte restore -- is exactly what the
        // profile's KRWCapabilityValidatedHWXCarriers bit records, measured on
        // hardware and checked into the table. Running it again on every tap
        // proves nothing new and costs fourteen minutes, so a validated row
        // goes straight to work and only shows that the primitive is live.
        // Pass --krw-proof to demand the whole suite anyway; a row WITHOUT the
        // bit still runs it, because such a row has nothing else to stand on.
        BOOL rowValidated =
            (sessionInfo.capabilities & KRWCapabilityValidatedHWXCarriers) != 0;
        if (stableSocket || (!proofDuringInit && !rowValidated)) {
            [self setRunTitle:@"TESTING"];
            [self appendStage:[NSString stringWithFormat:@"2/2  %@", suite]];
            [self append:stableSocket ?
                @"Checking a kernel read, write, restore, and 128 socket reads." :
                @"Verifying read, write, allocation and exact restore."];
            status = krw_run_probe();
            if (status != KRWStatusOK) {
                NSString *proofError = [krw_last_error() copy];
                if (stableSocket) {
                    int closeStatus = krw_deinit();
                    if (closeStatus != KRWStatusOK) {
                        [self append:[NSString stringWithFormat:
                            @"Cleanup failed: %@", krw_last_error()]];
                    }
                }
                [self appendStage:@"FAIL"];
                [self append:proofError ?: @"Conformance failed."];
                [self finish:status];
                return;
            }
        }

        KRWInfo info = krw_info();
        if (stableSocket) {
            status = krw_deinit();
            if (status != KRWStatusOK) {
                [self appendStage:@"FAIL"];
                [self append:[NSString stringWithFormat:
                    @"Socket cleanup failed: %@", krw_last_error()]];
                [self finish:status];
                return;
            }
        }
        if (!stableSocket && !proofDuringInit && rowValidated) {
            // Not the suite -- one read, so the launch still ends on an
            // observed kernel value rather than on an assertion about one.
            [self setRunTitle:@"CHECKING"];
            [self appendStage:@"2/2  liveness"];
            [self append:@"Reading one kernel qword to confirm the primitive "
                          "is live."];
            // READ THE KERNEL MACH-O HEADER, NOT info.readableBase.
            // readableBase/readableSize describe which addresses the primitive
            // ACCEPTS -- the whole canonical kernel half, 0xffff800000000000 up
            // -- and that lower bound is not mapped. Reading it forged
            // envelope = 0xffff800000000000 - 0x40 into the context's +0x2718,
            // aned dereferenced it at +0x40, and the kernel took a level-0
            // translation fault at 0xfffffff00894fc74. kernelBase is the
            // com.apple.kernel fileset entry's mach_header_64, always mapped and
            // read-only, and its first word is a value we can check rather than
            // merely print.
            uint64_t live = 0;
            int liveStatus = krw_kreadbuf(info.kernelBase, &live, sizeof(live));
            if (liveStatus != KRWStatusOK) {
                [self appendStage:@"FAIL"];
                [self append:krw_last_error() ?: @"Liveness read failed."];
                [self finish:liveStatus];
                return;
            }
            if ((uint32_t)live != 0xfeedfacfu) {
                [self appendStage:@"FAIL"];
                [self append:[NSString stringWithFormat:
                    @"Liveness read returned %#llx at %#llx; expected a "
                     "mach_header_64 beginning 0xfeedfacf. The read completed "
                     "but did not return kernel memory.", live, info.kernelBase]];
                [self finish:KRWStatusPrimitiveFailed];
                return;
            }
            [self append:[NSString stringWithFormat:
                @"Kernel read OK: [%#llx] = %#llx (MH_MAGIC_64)",
                info.kernelBase, live]];

            // AND A WRITE, because a launch that only reads says nothing about
            // the write primitive. The target is info.reversibleScratchBase --
            // the span the engine reserves for exactly this and documents as
            // borrowable provided the caller restores it. It sits at
            // scratchAddress + 0x2810, clear of the forged read context's
            // +0x2710/+0x2718/+0x2748/+0x2750 fields and of the exact-bind
            // sentinel vector above it.
            //
            // The order matters on this row. The write carrier is a monotonic
            // max store, so an exact store of a chosen value needs the target
            // at or below it; clearing first guarantees that. The clear is the
            // read-sink lowering, which is available here because the target is
            // inside the scratch window. krw_kwritebuf verifies every qword it
            // stores by reading it back, so a value it could not reach comes
            // back as an error rather than a false PASS -- each call therefore
            // costs one kernel read on top of the carrier.
            const uint64_t slot = info.reversibleScratchBase;
            if (slot == 0) {
                [self appendStage:@"FAIL"];
                [self append:@"No reversible scratch span to write to."];
                [self finish:KRWStatusNotReady];
                return;
            }
            [self append:[NSString stringWithFormat:
                @"Writing to the reversible scratch span at %#llx.", slot]];
            // NO SEPARATE READ-BACK, AND NO PRE-READ.  Each kernel read costs
            // about 21 s here, and both were duplicates. krw_kwritebuf already
            // reads every qword it stores back and compares it -- that is what
            // CLEAN_WRITE PASS means and what makes a value it could not reach
            // come back as an error instead of a false PASS -- so an extra read
            // confirms nothing the write did not already confirm. And the span
            // is the engine's reserved, borrowable scratch, restored to zero,
            // so reading what was there first only paid to learn it.
            const uint64_t marker = 0x5445524d494e5553ULL;  // "TERMINUS"
            int wStatus = krw_kwritebuf(slot, &marker, sizeof(marker));
            if (wStatus != KRWStatusOK) {
                [self appendStage:@"FAIL"];
                [self append:krw_last_error() ?: @"Write check failed."];
                [self finish:wStatus];
                return;
            }
            [self append:[NSString stringWithFormat:
                @"Kernel write OK: [%#llx] = %#llx, verified by read-back.",
                slot, marker]];

            // Put it back, so the span is as the engine handed it over.
            const uint64_t restoreClear = 0;
            int rStatus = krw_kwritebuf(slot, &restoreClear,
                                        sizeof(restoreClear));
            [self append:rStatus == KRWStatusOK ?
                @"Scratch restored to 0." :
                [NSString stringWithFormat:
                    @"WARNING: scratch left holding %#llx -- %@",
                    marker, krw_last_error() ?: @"restore failed"]];
            suite = @"read/write liveness check";
        }
        [self appendStage:@"PASS"];
        [self append:[NSString stringWithFormat:@"%@ passed.", suite]];
        [self append:[NSString stringWithFormat:
            @"Kernel base: %#llx\nKernel slide: %#llx\nCapabilities: %#llx",
            info.kernelBase, info.kernelSlide, info.capabilities]];
        [self finish:KRWStatusOK];
    });
}

@end


@interface TerminusSceneDelegate : UIResponder <UIWindowSceneDelegate>
@property(nonatomic) UIWindow *window;
@end

@implementation TerminusSceneDelegate

- (void)scene:(UIScene *)scene
    willConnectToSession:(UISceneSession *)session
                 options:(UISceneConnectionOptions *)options
{
    (void)session;
    (void)options;
    if (![scene isKindOfClass:UIWindowScene.class]) return;

    self.window = [[UIWindow alloc] initWithWindowScene:(UIWindowScene *)scene];
    self.window.rootViewController = [TerminusViewController new];
    [self.window makeKeyAndVisible];
}

@end


@interface TerminusAppDelegate : UIResponder <UIApplicationDelegate>
@end

@implementation TerminusAppDelegate

- (BOOL)application:(UIApplication *)application
    didFinishLaunchingWithOptions:(NSDictionary *)options
{
    (void)options;
    application.idleTimerDisabled = YES;
    return YES;
}

@end


int main(int argc, char *argv[])
{
    @autoreleasepool {
        return UIApplicationMain(argc, argv, nil,
            NSStringFromClass(TerminusAppDelegate.class));
    }
}
