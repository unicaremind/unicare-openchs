import jenkins.model.Jenkins
import hudson.security.HudsonPrivateSecurityRealm
import hudson.security.FullControlOnceLoggedInAuthorizationStrategy
import hudson.model.FreeStyleProject
import hudson.tasks.Shell
import hudson.tasks.ArtifactArchiver
import hudson.tasks.LogRotator

def j = Jenkins.get()
def realm = new HudsonPrivateSecurityRealm(false)
realm.createAccount('nhsa-admin', new File('/run/nhsa-admin-password').text.trim())
j.setSecurityRealm(realm)
def authorization = new FullControlOnceLoggedInAuthorizationStrategy()
authorization.setAllowAnonymousRead(false)
j.setAuthorizationStrategy(authorization)
j.setNumExecutors(1)
j.setSlaveAgentPort(-1)
j.setMarkupFormatter(new hudson.markup.EscapedMarkupFormatter())
def job = j.getItem('nhsa-test-acceptance')
if (job == null) {
    job = j.createProject(FreeStyleProject, 'nhsa-test-acceptance')
    job.setDescription('Test only. Pinned Gitee source commits; no production approval. Manual trigger.')
    job.setConcurrentBuild(false)
    job.setBuildDiscarder(new LogRotator(14, 10, 14, 10))
    job.getBuildersList().add(new Shell(new File('/run/nhsa-build.sh').text))
    def archive = new ArtifactArchiver('ci-summary.json')
    archive.setAllowEmptyArchive(false)
    job.getPublishersList().add(archive)
    job.save()
}
j.save()
