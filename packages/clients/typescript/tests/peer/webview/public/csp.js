// Report each violation of the content security policy to the driver.
document.addEventListener('securitypolicyviolation', (event) => {
  const report = {
    step: 'csp',
    directive: event.violatedDirective,
    blocked: event.blockedURI,
  };
  console.log('PROOF ' + JSON.stringify(report));
});
