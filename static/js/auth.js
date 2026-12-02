// Reveal the password only when the user explicitly toggles its visibility.
document.querySelectorAll('.auth-password-toggle').forEach(passwordToggle => {
    const passwordInput = document.getElementById(passwordToggle.getAttribute('aria-controls'));
    passwordToggle.hidden = false;
    passwordToggle.addEventListener('click', () => {
        const showPassword = passwordInput.type === 'password';
        passwordInput.type = showPassword ? 'text' : 'password';
        passwordToggle.setAttribute('aria-pressed', String(showPassword));
        passwordToggle.setAttribute('aria-label', showPassword ? 'Hide password' : 'Show password');
    });
});
