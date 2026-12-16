<?php
require __DIR__ . '/../app/bootstrap.php';
require PROJECT_ROOT . '/app/mailer.php';
require PROJECT_ROOT . '/app/draw-actions.php';
require_admin();
require PROJECT_ROOT . '/app/pages.php';

$store = event_store();
$state = $store->read();
$visible = [];
$error = handle_draw_form($store, $state, $visible);
$draw = $state['draw'];
$assignments = $draw['assignments'] ?? [];
$organizer = $state['event']['organizer_id'] ?? null;
$participating = $organizer !== null;
$showByDefault = !$participating && array_key_exists('organizer_id', $state['event'] ?? []);
if (!posted() && $showByDefault && field($_GET, 'hide') !== '1') {
    $visible = $assignments;
}
$sent = count(array_filter(array_column($assignments, 'sent_at')));
$mailReady = smtp_settings() !== null;
$canReveal = !$participating || organizer_opened($state);
$title = 'Admin';
require PROJECT_ROOT . '/app/header.php';
?>
<div class="page-heading">
    <h1>Admin</h1>
    <p class="intro"><?= $state['event'] ? e($state['event']['name']) : 'Draw names and share private reveal links.' ?></p>
</div>
<?php if ($error): ?><p class="notice error" role="alert"><?= e($error) ?></p><?php endif; ?>
<?php if ($draw === null): ?>
    <section class="panel form-panel">
        <h2>Draw names</h2>
        <p>Each person gives one gift and receives one gift. Nobody draws their own name.</p>
        <?php $names = array_map('mb_strtolower', array_column($state['participants'], 'name')); ?>
        <?php if (count(array_unique($names)) < count($names)): ?>
            <p class="notice">Two or more participants share a name. <a href="admin.php">Check the roster</a> for duplicate entries or add a last initial so everyone can identify their recipient.</p>
        <?php endif; ?>
        <p><strong><?= count($state['participants']) ?></strong> on the roster</p>
        <?php if ($state['event'] === null): ?>
            <a class="button" href="setup.php">Set up the event</a>
        <?php elseif (count($state['participants']) < 2): ?>
            <a class="button" href="admin.php">Add at least two participants</a>
        <?php else: ?>
            <?php draw_button('generate', 'Generate assignments'); ?>
        <?php endif; ?>
    </section>
<?php else: ?>
    <?php if (valid_assignments($state['participants'], $assignments)): ?>
    <section class="panel">
        <div class="split card-heading">
            <div>
                <h2>Assignments</h2>
                <p class="intro"><?= $sent ?> of <?= count($assignments) ?> invitations accepted by the mail server</p>
                <p class="muted">Inbox delivery is unconfirmed. If an invitation is missing, check junk and quarantine before resending.</p>
            </div>
            <div class="actions">
                <?php if ($participating): ?>
                    <a class="button" href="<?= e(reveal_path(link_token($draw, $organizer))) ?>">Go to my present</a>
                <?php endif; ?>
                <?php if ($canReveal): ?>
                    <?php if (count($visible) < count($assignments)): ?>
                        <?php draw_button('reveal_all', 'Reveal all', $draw['id'], '', 'secondary'); ?>
                    <?php endif; ?>
                    <?php if ($visible): ?><a class="button secondary" href="reveal.php?hide=1">Hide assignments</a><?php endif; ?>
                <?php endif; ?>
                <?php if ($mailReady && $sent < count($assignments)): ?>
                    <?php draw_button('send_all', 'Email unsent links', $draw['id']); ?>
                <?php endif; ?>
            </div>
        </div>
        <?php if (!$mailReady): ?>
            <p class="notice">Run Connect Gmail.command in this tracker folder, then refresh this page to enable email.</p>
        <?php endif; ?>
        <ul class="records">
            <?php foreach ($assignments as $giver => $assignment): ?>
                <?php
                $person = $state['participants'][$giver];
                ?>
                <li class="record assignment">
                    <div class="record-info">
                        <strong><?= e($person['name']) ?></strong>
                        <span class="muted"><?= e($person['email']) ?> · <?= $assignment['sent_at'] ? 'Accepted by mail server' : 'Email pending' ?></span>
                        <?php if (isset($visible[$giver])): ?>
                            <span class="match">Giving to <strong><?= e($state['participants'][$assignment['recipient']]['name']) ?></strong></span>
                        <?php endif; ?>
                    </div>
                    <div class="actions">
                        <?php if ($canReveal && !isset($visible[$giver])): ?>
                            <?php draw_button('reveal_one', 'Reveal ' . $person['name'], $draw['id'], (string) $giver, 'subtle'); ?>
                        <?php endif; ?>
                        <?php if ($mailReady && $assignment['sent_at'] === null): ?>
                            <?php draw_button('send_one', 'Email link', $draw['id'], (string) $giver, 'secondary'); ?>
                        <?php elseif ($mailReady): ?>
                            <?php draw_button('resend_one', 'Resend link', $draw['id'], (string) $giver, 'secondary'); ?>
                        <?php endif; ?>
                        <?php if ($canReveal): ?>
                            <?php $url = invitation_url($state, (string) $giver); ?>
                            <details class="link-details">
                                <summary>Share link</summary>
                                <label class="sr-only" for="link-<?= e($giver) ?>">Private link for <?= e($person['name']) ?></label>
                                <input id="link-<?= e($giver) ?>" type="url" readonly value="<?= e($url) ?>">
                                <button type="button" class="secondary copy" data-copy="link-<?= e($giver) ?>">Copy link</button>
                                <span class="sr-only" role="status"></span>
                            </details>
                        <?php endif; ?>
                    </div>
                </li>
            <?php endforeach; ?>
        </ul>
    </section>
    <?php else: ?>
        <p class="notice error" role="alert">The assignments don’t match the roster. Reset this draw and generate new assignments.</p>
    <?php endif; ?>
    <section class="panel reset-panel">
        <h2>Reset draw</h2>
        <p>Use a reset to unlock the roster and event settings for changes. Previously emailed GitHub gift links will still open the old assignments.</p>
        <form method="post" action="reveal.php" class="stack">
            <?php csrf_field(); ?>
            <input type="hidden" name="action" value="reset">
            <input type="hidden" name="draw" value="<?= e($draw['id']) ?>">
            <label class="checkbox"><input type="checkbox" name="confirm" value="yes" required> Remove these assignments from this tracker</label>
            <button class="danger" type="submit">Reset draw</button>
        </form>
    </section>
    <script src="app.js" defer></script>
<?php endif; ?>
<?php require PROJECT_ROOT . '/app/footer.php'; ?>
