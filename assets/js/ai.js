// assets/js/ai.js
document.addEventListener('DOMContentLoaded', function() {
    const input = document.getElementById('aiCommandInput');
    const results = document.getElementById('aiCommandResults');
    
    if (!input) return;

    let timeout = null;
    input.addEventListener('input', function() {
        clearTimeout(timeout);
        const query = input.value.trim();
        if (query.length < 3) return;

        timeout = setTimeout(() => {
            results.innerHTML = '<div style="padding: 20px; text-align: center;"><div class="spinner"></div> Processing...</div>';
            
            fetch(`ai_chat.php?msg=${encodeURIComponent(query)}`)
                .then(res => res.json())
                .then(data => {
                    if (data.reply) {
                        results.innerHTML = `
                            <div class="ai-command-result-item" style="cursor: default; flex-direction: column; align-items: flex-start;">
                                <div style="font-weight: 600; font-size: 13px; color: var(--primary); margin-bottom: 8px;">AI Response:</div>
                                <div style="font-size: 15px; color: var(--text-main); line-height: 1.5;">${data.reply}</div>
                                <div style="margin-top: 12px; font-size: 11px; color: var(--text-muted);">Context used: CRM Analytics + Today's Schedule</div>
                            </div>
                        `;
                    }
                })
                .catch(err => {
                    results.innerHTML = '<div style="padding: 20px; text-align: center; color: var(--danger);">Error processing AI request.</div>';
                });
        }, 500);
    });
});
