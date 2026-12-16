<?php
declare(strict_types=1);

use PHPMailer\PHPMailer\PHPMailer;
use PHPMailer\PHPMailer\Exception as MailException;

function smtp_settings(): ?array
{
    $smtp = app_config('smtp', []);
    if (!empty($smtp['username']) && empty($smtp['password'])) {
        return null;
    }
    return !empty($smtp['host']) && filter_var($smtp['from_email'] ?? '', FILTER_VALIDATE_EMAIL)
        ? $smtp : null;
}

function smtp_client(array $smtp): PHPMailer
{
    $source = PROJECT_ROOT . '/vendor/phpmailer/src/';
    require_once $source . 'Exception.php';
    require_once $source . 'SMTP.php';
    require_once $source . 'PHPMailer.php';

    $mail = new PHPMailer(true);
    $mail->isSMTP();
    $mail->Host = $smtp['host'];
    $mail->Port = (int) ($smtp['port'] ?? 587);
    $mail->SMTPSecure = $smtp['encryption'] ?? PHPMailer::ENCRYPTION_STARTTLS;
    $mail->SMTPAutoTLS = $mail->SMTPSecure !== '';
    $mail->SMTPAuth = ($smtp['username'] ?? '') !== '';
    $mail->Username = $smtp['username'] ?? '';
    $mail->Password = $smtp['password'] ?? '';
    $mail->Timeout = 15;
    $mail->getSMTPInstance()->Timelimit = 30;
    $mail->CharSet = PHPMailer::CHARSET_UTF8;
    $mail->setFrom($smtp['from_email'], $smtp['from_name'] ?? 'Secret Santa Tracker');
    return $mail;
}

function send_invitation(array $smtp, array $event, array $person, string $url): string
{
    $mail = smtp_client($smtp);
    $mail->addAddress($person['email'], $person['name']);
    $mail->MessageID = '<' . bin2hex(random_bytes(16)) . '@' . explode('@', $mail->From, 2)[1] . '>';
    $mail->Subject = $event['name'] . ' – Your Secret Santa link';
    $mail->isHTML(true);
    $mail->Encoding = 'quoted-printable';

    // Keep the full URL in both versions, including the private part after #.
    $hello = 'Hi ' . $person['name'] . ',';
    $intro = 'Your Secret Santa assignment for ' . $event['name'] . ' is ready.';
    $note = 'Only you should open this link. Please keep your assignment a surprise.';
    $mail->Body = '<p>' . htmlspecialchars($hello) . '</p><p>' . htmlspecialchars($intro)
        . '</p><p><a href="' . htmlspecialchars($url, ENT_QUOTES, 'UTF-8')
        . '">Open your present</a></p><p>' . $note . '</p>';
    $mail->AltBody = "$hello\n\n$intro\n\nOpen your present:\n$url\n\n$note";
    $mail->send();
    if (PHP_SAPI === 'cli-server') {
        error_log('SMTP accepted ' . gmdate(DATE_ATOM) . ' Message-ID ' . $mail->getLastMessageID());
    }
    return $mail->getLastMessageID();
}

function send_reveal_links(EventStore $store, string $drawId, ?string $giver, bool $resend = false): void
{
    $smtp = smtp_settings();
    if ($smtp === null) {
        throw new DomainException('Configure SMTP before sending reveal links. You can still copy links from this page.');
    }
    $state = $store->read();
    require_current_draw($state, $drawId);
    if ($resend && $giver === null) { throw new DomainException('Select one participant.'); }
    if ($giver !== null && !isset($state['draw']['assignments'][$giver])) {
        throw new DomainException('Choose a participant from this draw.');
    }
    $ids = $giver === null ? array_keys($state['draw']['assignments']) : [$giver];

    $sent = $failed = 0;
    $started = microtime(true);
    $paused = false;
    $messageId = '';
    foreach ($ids as $id) {
        if (!$resend && $state['draw']['assignments'][$id]['sent_at'] !== null) {
            continue;
        }
        if (microtime(true) - $started >= 15) {
            $paused = true;
            break;
        }
        try {
            $didSend = $store->change(function (array &$current) use ($drawId, $smtp, $id, $resend, &$messageId): bool {
                require_current_draw($current, $drawId);
                $draw = &$current['draw'];
                if (!$resend && $draw['assignments'][$id]['sent_at'] !== null) {
                    return false;
                }
                // Hold the draw lock through delivery so simultaneous requests skip links already sent.
                $url = invitation_url($current, (string)$id);
                $messageId = send_invitation($smtp, $current['event'], $current['participants'][$id], $url);
                $draw['assignments'][$id]['sent_at'] = gmdate(DATE_ATOM);
                return true;
            });
            $sent += (int) $didSend;
        } catch (MailException $error) {
            $failed++;
            // Avoid printing raw exceptions containing addresses or server replies.
            $reason = match (true) {
                str_contains($error->getMessage(), 'authenticate') => 'Sign-in failed. Check the Gmail connection.',
                str_contains($error->getMessage(), 'recipients failed') => 'Check the recipient address.',
                str_contains($error->getMessage(), 'connect') => 'Could not connect to the mail server.',
                default => 'Check Gmail for a rejection notice before retrying.',
            };
            error_log('Secret Santa Tracker: ' . $reason);
        }
    }

    if ($sent === 0 && $failed === 0 && !$paused) {
        notice('The selected links have already been sent.');
        return;
    }
    $message = "Accepted by mail server: $sent. Send failures: $failed.";
    if ($failed > 0) {
        $message .= ' ' . $reason;
    }
    if ($paused) {
        $message .= ' Use the send controls again to try the remaining links.';
    }
    if ($sent && $giver !== null) {
        $message .= ' Message-ID ' . $messageId;
    }
    notice($message, $failed > 0 ? 'error' : 'success');
}
